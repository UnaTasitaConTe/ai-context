"""Graph Engine: construcción bajo demanda, almacenamiento y consultas (Fase 6).

SQLite es la fuente de verdad; la proyección en Valkey (aristas entrantes por nodo) acelera
el análisis de impacto y, si falla, las consultas usan SQLite. No depende de MCP ni de
Valkey directamente: recibe `source` (fragmentos del índice), `projection` y, opcional, `facts_cache`
(hechos de extracción por archivo) inyectados.
"""
from __future__ import annotations

import json
import threading
import time
import uuid
from collections import deque
from typing import Callable, Protocol

from shared import db

from .build import EDGE_TYPES, GraphBuilder
from .extract import FileFacts, extract, extractor_version

APPROX_NOTICE = ("Grafo aproximado: se extrae con expresiones regulares (sin compilador) a partir del índice; "
                 "las aristas 'low' son ambiguas o heurísticas. Verifique en el código antes de decidir.")
MAX_DEPTH = 4
MAX_RESULTS = 300
_EDGE_PRIORITY = {t: i for i, t in enumerate(
    ("handles", "implements", "inherits", "resolves", "imports", "tests", "uses", "declares"))}


class GraphError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


class GraphSource(Protocol):
    def index_version(self, project: str) -> str | None: ...

    def files(self, project: str) -> list[dict] | None:
        """[{path, sha256, text, is_test}] de los archivos del índice, o None si no está disponible."""


class GraphProjection(Protocol):
    def publish(self, project: str, build_id: str, incoming: dict[str, list[str]]) -> None: ...

    def incoming(self, project: str, build_id: str, node_ids: list[str]) -> dict[str, list[str]] | None: ...

    def drop(self, project: str) -> None: ...


class FactsCache(Protocol):
    """Hechos de extracción por archivo, válidos mientras no cambie el `sha256`, `is_test` ni `version`."""

    def get_many(self, project: str, version: str, files: list[dict]) -> dict[str, FileFacts]: ...

    def put_many(self, project: str, version: str, entries: list[tuple[dict, FileFacts]]) -> None: ...

    def drop(self, project: str) -> None: ...


def _edge_member(src: str, etype: str, conf: str, path: str, line: int) -> str:
    return json.dumps([src, etype, conf, path, line], ensure_ascii=False, separators=(",", ":"))


class GraphEngine:
    def __init__(self, path=None, source: GraphSource | None = None, projection: GraphProjection | None = None,
                 clock: Callable[[], int] | None = None, facts_cache: FactsCache | None = None):
        self.path = path
        self.source = source
        self.projection = projection
        self.facts_cache = facts_cache
        self.clock = clock or (lambda: int(time.time() * 1000))
        self._locks: dict[str, threading.Lock] = {}
        self._locks_guard = threading.Lock()

    # ------------------------------------------------------------------ #
    # Construcción
    # ------------------------------------------------------------------ #
    def _lock(self, project: str) -> threading.Lock:
        with self._locks_guard:
            return self._locks.setdefault(project, threading.Lock())

    def _build_row(self, project: str) -> dict | None:
        conn = db.connect(self.path)
        try:
            cur = conn.execute("SELECT * FROM graph_build WHERE project = ?", (project,))
            row = cur.fetchone()
            return {d[0]: v for d, v in zip(cur.description, row)} if row else None
        finally:
            conn.close()

    def ensure_built(self, project: str) -> dict:
        """Construye el grafo si no existe o si cambió el index_version del proyecto (D2)."""
        if self.source is None:
            raise GraphError("unavailable", "No hay acceso al índice para construir el grafo.")
        current = self.source.index_version(project)
        row = self._build_row(project)
        if not (row and row["index_version"] == current):
            with self._lock(project):
                row = self._build_row(project)
                if not (row and row["index_version"] == current):
                    row = self.build(project, current)
        self._touch(project)
        return row

    def _touch(self, project: str) -> None:
        """Marca el uso del grafo (para borrar después los que no se consultan)."""
        conn = db.connect(self.path)
        try:
            with db.write_tx(conn):
                conn.execute("UPDATE graph_build SET last_used_at = ? WHERE project = ?", (self.clock(), project))
        finally:
            conn.close()

    def prune(self, keep: set[str], max_age_days: int = 30) -> list[str]:
        """Borra (SQLite y proyección) los grafos de proyectos fuera de `keep` o sin consultar en
        `max_age_days` días. Devuelve los proyectos eliminados."""
        limit = self.clock() - int(max_age_days) * 86_400_000
        conn = db.connect(self.path)
        try:
            with db.write_tx(conn):
                rows = conn.execute("SELECT project, COALESCE(last_used_at, built_at) FROM graph_build").fetchall()
                victims = [p for p, used in rows if p not in keep or used < limit]
                for p in victims:
                    conn.execute("DELETE FROM graph_edge WHERE project = ?", (p,))
                    conn.execute("DELETE FROM graph_node WHERE project = ?", (p,))
                    conn.execute("DELETE FROM graph_build WHERE project = ?", (p,))
        finally:
            conn.close()
        if self.projection is not None:
            for p in victims:
                try:
                    self.projection.drop(p)
                except Exception:  # noqa: BLE001
                    pass
        if self.facts_cache is not None:
            for p in victims:
                try:
                    self.facts_cache.drop(p)
                except Exception:  # noqa: BLE001
                    pass
        return victims

    def _cached_facts(self, project: str, files: list[dict]) -> dict[str, FileFacts]:
        """Hechos ya extraídos de archivos sin cambios; si la caché falla, se extrae todo."""
        if self.facts_cache is None:
            return {}
        try:
            return self.facts_cache.get_many(project, extractor_version(), files)
        except Exception:  # noqa: BLE001 - la caché es un acelerador, no la fuente de verdad
            return {}

    def _store_facts(self, project: str, fresh: list[tuple[dict, FileFacts]]) -> None:
        if self.facts_cache is None or not fresh:
            return
        try:
            self.facts_cache.put_many(project, extractor_version(), fresh)
        except Exception:  # noqa: BLE001
            pass

    def build(self, project: str, index_version: str | None = None) -> dict:
        t0 = time.time()
        files = self.source.files(project)
        if files is None:
            raise GraphError("index_unavailable", f"El índice del proyecto {project} no está disponible.")
        facts, shas, fresh = [], {}, []
        cached = self._cached_facts(project, files)
        for f in files:
            fx = cached.get(f["path"])
            if fx is None:
                fx = extract(f["path"], f["text"], bool(f.get("is_test")))
                if fx:
                    fresh.append((f, fx))
            if fx:
                facts.append(fx)
                shas[f["path"]] = f.get("sha256")
        self._store_facts(project, fresh)
        nodes, edges = GraphBuilder(facts, shas).build()
        build_id = uuid.uuid4().hex[:12]
        now = self.clock()
        conn = db.connect(self.path)
        try:
            with db.write_tx(conn):
                conn.execute("DELETE FROM graph_edge WHERE project = ?", (project,))
                conn.execute("DELETE FROM graph_node WHERE project = ?", (project,))
                conn.executemany(
                    "INSERT INTO graph_node (project, id, kind, name, fqname, lang, path, line) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    [(project, n.id, n.kind, n.name, n.fqname, n.lang, n.path, n.line) for n in nodes])
                conn.executemany(
                    "INSERT INTO graph_edge (project, src, dst, type, confidence, path, line, sha256) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    [(project, e.src, e.dst, e.type, e.confidence, e.path, e.line, e.sha256) for e in edges])
                duration = int((time.time() - t0) * 1000)
                conn.execute(
                    "INSERT INTO graph_build (project, index_version, build_id, built_at, files, nodes, edges, "
                    "duration_ms) VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(project) DO UPDATE SET "
                    "index_version = excluded.index_version, build_id = excluded.build_id, "
                    "built_at = excluded.built_at, files = excluded.files, nodes = excluded.nodes, "
                    "edges = excluded.edges, duration_ms = excluded.duration_ms",
                    (project, index_version, build_id, now, len(facts), len(nodes), len(edges), duration))
        finally:
            conn.close()
        if self.projection is not None:
            incoming: dict[str, list[str]] = {}
            for e in edges:
                incoming.setdefault(e.dst, []).append(_edge_member(e.src, e.type, e.confidence, e.path, e.line))
            try:
                self.projection.publish(project, build_id, incoming)
            except Exception:  # noqa: BLE001 - la proyección es un acelerador, no la fuente de verdad
                pass
        return self._build_row(project)

    # ------------------------------------------------------------------ #
    # Consultas
    # ------------------------------------------------------------------ #
    def _find_targets(self, conn, project: str, target: str) -> list[dict]:
        t = target.strip().replace("\\", "/")
        cur = conn.execute(
            "SELECT id, kind, name, fqname, lang, path, line FROM graph_node WHERE project = ? AND "
            "(id = ? OR fqname = ? OR (kind != 'file' AND name = ?) OR (kind = 'file' AND lower(path) = lower(?))) "
            "LIMIT 20", (project, t, t, t, t))
        rows = [{d[0]: v for d, v in zip(cur.description, r)} for r in cur.fetchall()]
        files = [r for r in rows if r["kind"] == "file"]
        if files:                                        # un archivo: también sus tipos declarados
            cur = conn.execute("SELECT id, kind, name, fqname, lang, path, line FROM graph_node "
                               "WHERE project = ? AND path = ? AND kind != 'file'", (project, files[0]["path"]))
            rows += [{d[0]: v for d, v in zip(cur.description, r)} for r in cur.fetchall()]
        return rows

    def _incoming_sql(self, conn, project: str, ids: list[str]) -> dict[str, list[list]]:
        out: dict[str, list[list]] = {i: [] for i in ids}
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            cur = conn.execute(
                f"SELECT dst, src, type, confidence, path, line FROM graph_edge WHERE project = ? "
                f"AND dst IN ({','.join('?' * len(chunk))})", (project, *chunk))
            for dst, src, etype, conf, path, line in cur.fetchall():
                out[dst].append([src, etype, conf, path, line])
        return out

    def _incoming(self, conn, project: str, build_id: str, ids: list[str]) -> tuple[dict[str, list[list]], str]:
        if self.projection is not None:
            try:
                got = self.projection.incoming(project, build_id, ids)
                if got is not None:
                    return {k: [json.loads(m) for m in v] for k, v in got.items()}, "valkey"
            except Exception:  # noqa: BLE001
                pass
        return self._incoming_sql(conn, project, ids), "sqlite"

    def impact(self, project: str, target: str, depth: int = 2, include_low: bool = False,
               edge_types: list[str] | None = None, limit: int = 100) -> dict:
        """Lo que depende de `target` (aristas entrantes), hasta `depth` niveles."""
        depth = max(1, min(int(depth), MAX_DEPTH))
        limit = max(1, min(int(limit), MAX_RESULTS))
        types = set(edge_types or EDGE_TYPES) - {"declares"}
        bad = types - set(EDGE_TYPES)
        if bad:
            raise GraphError("invalid_argument", f"Tipos de arista no válidos: {sorted(bad)}")
        build = self.ensure_built(project)
        conn = db.connect(self.path)
        try:
            targets = self._find_targets(conn, project, target)
            if not targets:
                return {"build": build, "targets": [], "dependents": [], "source": None,
                        "message": f"'{target}' no está en el grafo (pruebe con el nombre del tipo o la ruta)."}
            seen = {t["id"]: 0 for t in targets}
            frontier = [t["id"] for t in targets]
            found: list[dict] = []
            source = None
            for level in range(1, depth + 1):
                if not frontier or len(found) >= limit:
                    break
                inc, source = self._incoming(conn, project, build["build_id"], frontier)
                # Si un dependiente llega por varias aristas, se muestra la más específica
                # (handles antes que uses) y, a igualdad, la de confianza alta.
                best: dict[str, tuple] = {}
                for dst, edges in inc.items():
                    for src, etype, conf, path, line in edges:
                        if etype not in types or (conf == "low" and not include_low) or src in seen:
                            continue
                        rank = (_EDGE_PRIORITY.get(etype, 99), conf != "high", dst, path, line)
                        if src not in best or rank < best[src][0]:
                            best[src] = (rank, {"type": etype, "to": dst, "confidence": conf, "path": path,
                                                "line": line})
                nxt = []
                for src in sorted(best, key=lambda s: best[s][0]):
                    if len(found) >= limit:
                        break
                    seen[src] = level
                    nxt.append(src)
                    found.append({"node": src, "distance": level, "via": best[src][1]})
                frontier = nxt
            nodes = self._nodes(conn, project, [f["node"] for f in found])
            for f in found:
                f.update(nodes.get(f["node"], {}))
            return {"build": build, "targets": targets, "dependents": found, "source": source,
                    "truncated": len(found) >= limit}
        finally:
            conn.close()

    def _nodes(self, conn, project: str, ids: list[str]) -> dict[str, dict]:
        out = {}
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            cur = conn.execute(f"SELECT id, kind, name, path, line FROM graph_node WHERE project = ? "
                               f"AND id IN ({','.join('?' * len(chunk))})", (project, *chunk))
            for nid, kind, name, path, line in cur.fetchall():
                out[nid] = {"kind": kind, "name": name, "path": path, "line": line}
        return out

    def neighbors(self, project: str, target: str, direction: str = "both", edge_types: list[str] | None = None,
                  include_low: bool = True, limit: int = 100) -> dict:
        if direction not in ("in", "out", "both"):
            raise GraphError("invalid_argument", "'direction' debe ser in, out o both.")
        limit = max(1, min(int(limit), MAX_RESULTS))
        build = self.ensure_built(project)
        conn = db.connect(self.path)
        try:
            targets = self._find_targets(conn, project, target)
            ids = [t["id"] for t in targets]
            out = {"build": build, "targets": targets, "incoming": [], "outgoing": []}
            if not ids:
                return out
            types = list(edge_types or EDGE_TYPES)
            bad = set(types) - set(EDGE_TYPES)
            if bad:
                raise GraphError("invalid_argument", f"Tipos de arista no válidos: {sorted(bad)}")
            confs = ["high", "low"] if include_low else ["high"]
            marks = ",".join("?" * len(ids))
            for key, col, other, wanted in (("incoming", "dst", "src", direction in ("in", "both")),
                                            ("outgoing", "src", "dst", direction in ("out", "both"))):
                if not wanted:
                    continue
                cur = conn.execute(
                    f"SELECT e.{other}, e.type, e.confidence, e.path, e.line, n.name, n.kind, n.path "
                    f"FROM graph_edge e LEFT JOIN graph_node n ON n.project = e.project AND n.id = e.{other} "
                    f"WHERE e.project = ? AND e.{col} IN ({marks}) AND e.type IN ({','.join('?' * len(types))}) "
                    f"AND e.confidence IN ({','.join('?' * len(confs))}) ORDER BY e.type, n.name LIMIT ?",
                    (project, *ids, *types, *confs, limit))
                for nid, etype, conf, path, line, name, kind, npath in cur.fetchall():
                    out[key].append({"node": nid, "name": name, "kind": kind, "node_path": npath, "type": etype,
                                     "confidence": conf, "path": path, "line": line})
            return out
        finally:
            conn.close()

    def status(self, project: str) -> dict:
        row = self._build_row(project)
        current = self.source.index_version(project) if self.source else None
        return {"built": row is not None, "build": row, "index_version": current,
                "stale": bool(row) and row["index_version"] != current}

    def stats(self) -> list[dict]:
        conn = db.connect(self.path)
        try:
            cur = conn.execute("SELECT * FROM graph_build ORDER BY project")
            return [{d[0]: v for d, v in zip(cur.description, r)} for r in cur.fetchall()]
        finally:
            conn.close()
