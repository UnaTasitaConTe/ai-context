"""Invalidation Engine: liga sujetos a hashes de archivo y detecta los desactualizados.

Reglas en docs/fase5-plan.md. El índice del repositorio es la referencia: una ligadura
es `fresh` mientras el sha256 del archivo en el índice coincida con el ligado. No depende
de Valkey ni de MCP: el acceso al índice llega como un `IndexReader` inyectado.
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from typing import Callable, Protocol

from shared import db

STATES = ("fresh", "stale", "unknown", "unbound")


class InvalidationError(Exception):
    """Error de contrato: `code` es estable y se devuelve al cliente."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


class IndexReader(Protocol):
    def lookup(self, project: str, paths: list[str]) -> dict[str, dict] | None:
        """{ruta normalizada: {"path": ruta del índice, "sha256": hash}} de las rutas
        presentes en el índice del proyecto; None si el índice no está disponible."""

    def index_version(self, project: str) -> str | None:
        """index_version del proyecto, o None si no está disponible."""


def normalize_path(path: str) -> str:
    """Clave de comparación: separadores '/', sin './' ni '/' inicial, en minúsculas
    (el índice resuelve las rutas sin distinguir mayúsculas)."""
    p = path.strip().replace("\\", "/")
    while p.startswith("./"):
        p = p[2:]
    return p.lstrip("/").lower()


_LINES_RE = re.compile(r"(\d+)(?:\s*[-–:]\s*L?(\d+))?")


def parse_lines(lines) -> tuple[int, int] | None:
    """'40-58', 'L40-L58', '40' -> (40, 58) / (40, 40); otra cosa -> None."""
    if not isinstance(lines, str):
        return None
    m = _LINES_RE.search(lines.replace("L", "").replace("l", ""))
    if not m:
        return None
    a = int(m.group(1))
    b = int(m.group(2)) if m.group(2) else a
    return (min(a, b), max(a, b)) if a > 0 else None


def chunk_hash(text: str) -> str:
    """Huella del texto de un fragmento del índice (16 hex)."""
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()[:16]


def _row(cur, row) -> dict:
    return {d[0]: v for d, v in zip(cur.description, row)}


class InvalidationEngine:
    def __init__(self, path=None, reader: IndexReader | None = None, clock: Callable[[], int] | None = None):
        self.path = path
        self.reader = reader
        self.clock = clock or (lambda: int(time.time() * 1000))

    # ------------------------------------------------------------------ #
    # Ligar
    # ------------------------------------------------------------------ #
    def bind(self, project: str, evidence: list[dict]) -> list[dict]:
        """Completa cada evidencia con `project` y el `sha256` actual del índice.
        Rechaza rutas que no están en el índice (D2) y hashes del cliente que no coinciden."""
        if not evidence:
            return []
        if self.reader is None:
            raise InvalidationError("index_unavailable", "No hay acceso al índice para ligar las evidencias.")
        try:
            found = self.reader.lookup(project, [e["path"] for e in evidence])
        except Exception:  # noqa: BLE001 - Valkey caído o similar
            found = None
        if found is None:
            raise InvalidationError("index_unavailable",
                                    f"El índice del proyecto {project} no está disponible; reindexe y reintente.")
        out = []
        for e in evidence:
            hit = found.get(normalize_path(e["path"]))
            if not hit:
                raise InvalidationError("evidence_not_indexed",
                                        f"La evidencia '{e['path']}' no está en el índice de {project}.")
            if e.get("sha256") and e["sha256"] != hit["sha256"]:
                raise InvalidationError("evidence_outdated",
                                        f"El sha256 indicado para '{e['path']}' no coincide con el índice; "
                                        "reindexe o revise el archivo.")
            item = {**e, "project": project, "path": hit["path"], "sha256": hit["sha256"]}
            hashes = self._cited_chunks(project, hit["path"], e.get("lines"))
            if hashes:
                item["chunks"] = hashes                    # dentro del contenido firmado
            out.append(item)
        return out

    def _chunks_of(self, project: str, path: str) -> list[dict] | None:
        fn = getattr(self.reader, "chunks", None)          # lectores sin fragmentos: regla de archivo
        if fn is None:
            return None
        try:
            return fn(project, path)
        except Exception:  # noqa: BLE001
            return None

    def _cited_chunks(self, project: str, path: str, lines) -> list[str] | None:
        """Hashes del texto de los fragmentos del índice que cubren las líneas citadas (Fase 9)."""
        span = parse_lines(lines)
        if span is None:
            return None
        chunks = self._chunks_of(project, path)
        if not chunks:
            return None
        a, b = span
        hashes = {chunk_hash(c["text"]) for c in chunks
                  if (c.get("start_line") or 0) <= b and (c.get("end_line") or 0) >= a}
        return sorted(hashes) or None

    @staticmethod
    def record(conn, subject: str, evidence: list[dict], now: int) -> None:
        """Guarda las ligaduras del sujeto dentro de la transacción del llamador."""
        for e in evidence:
            chunks = json.dumps(e["chunks"]) if e.get("chunks") else None
            conn.execute("INSERT OR REPLACE INTO binding (subject, project, path, sha256, created_at, chunk_hashes) "
                         "VALUES (?, ?, ?, ?, ?, ?)", (subject, e["project"], e["path"], e["sha256"], now, chunks))

    # ------------------------------------------------------------------ #
    # Evaluar
    # ------------------------------------------------------------------ #
    def _evaluate(self, conn, subjects: list[str]) -> dict[str, dict]:
        out = {s: {"state": "unbound", "reasons": []} for s in subjects}
        if not subjects:
            return out
        marks = ",".join("?" * len(subjects))
        cur = conn.execute(f"SELECT subject, project, path, sha256, chunk_hashes FROM binding "
                           f"WHERE subject IN ({marks})", tuple(subjects))
        rows = [_row(cur, r) for r in cur.fetchall()]
        by_project: dict[str, list[dict]] = {}
        for r in rows:
            by_project.setdefault(r["project"], []).append(r)
        index: dict[str, dict | None] = {}
        for project, items in by_project.items():
            try:
                index[project] = self.reader.lookup(project, sorted({r["path"] for r in items})) \
                    if self.reader else None
            except Exception:  # noqa: BLE001 - sin índice la frescura es desconocida, no un error
                index[project] = None
        verdict: dict[str, dict] = {}
        for r in rows:
            v = verdict.setdefault(r["subject"], {"stale": [], "unknown": False})
            found = index[r["project"]]
            if found is None:
                v["unknown"] = True
                continue
            hit = found.get(normalize_path(r["path"]))
            actual = hit["sha256"] if hit else None
            if actual == r["sha256"]:
                continue
            if actual is not None and r.get("chunk_hashes"):
                # El archivo cambió, pero solo cuenta si cambió alguno de los fragmentos citados
                # (aunque se hayan movido dentro del archivo).
                current = self._chunks_of(r["project"], r["path"])
                if current is None:
                    v["unknown"] = True
                    continue
                have = {chunk_hash(c["text"]) for c in current}
                missing = [h for h in json.loads(r["chunk_hashes"]) if h not in have]
                if not missing:
                    continue
                v["stale"].append({"project": r["project"], "path": r["path"], "expected": r["sha256"],
                                   "actual": actual, "chunks_changed": len(missing)})
                continue
            v["stale"].append({"project": r["project"], "path": r["path"],
                               "expected": r["sha256"], "actual": actual})
        for s, v in verdict.items():
            if v["stale"]:
                out[s] = {"state": "stale", "reasons": sorted(v["stale"], key=lambda x: (x["project"], x["path"]))}
            elif v["unknown"]:
                out[s] = {"state": "unknown", "reasons": []}
            else:
                out[s] = {"state": "fresh", "reasons": []}
        return out

    def evaluate(self, subjects: list[str]) -> dict[str, dict]:
        """Frescura actual de cada sujeto contra el índice (sin escribir nada)."""
        conn = db.connect(self.path)
        try:
            with db.read_tx(conn):
                return self._evaluate(conn, list(dict.fromkeys(subjects)))
        finally:
            conn.close()

    # ------------------------------------------------------------------ #
    # Barrido
    # ------------------------------------------------------------------ #
    def sweep(self) -> dict:
        """Reevalúa los sujetos de los proyectos cuyo index_version cambió desde la última
        vez y registra cada cambio de estado en `invalidation_event`."""
        conn = db.connect(self.path)
        try:
            projects = [r[0] for r in conn.execute("SELECT DISTINCT project FROM binding")]
            seen = dict(conn.execute("SELECT project, index_version FROM index_seen").fetchall())
        finally:
            conn.close()
        changed_projects = {}
        for p in projects:
            try:
                version = self.reader.index_version(p) if self.reader else None
            except Exception:  # noqa: BLE001
                version = None
            if p not in seen or seen[p] != version:
                changed_projects[p] = version
        if not changed_projects:
            return {"projects": 0, "subjects": 0, "changes": 0}

        conn = db.connect(self.path)
        try:
            with db.write_tx(conn):
                now = self.clock()
                marks = ",".join("?" * len(changed_projects))
                subjects = [r[0] for r in conn.execute(
                    f"SELECT DISTINCT subject FROM binding WHERE project IN ({marks})", tuple(changed_projects))]
                result = self._evaluate(conn, subjects)
                previous = dict(conn.execute(
                    f"SELECT subject, state FROM freshness WHERE subject IN ({','.join('?' * len(subjects))})",
                    tuple(subjects)).fetchall()) if subjects else {}
                changes = 0
                for s, r in result.items():
                    reasons = json.dumps(r["reasons"], ensure_ascii=False)
                    conn.execute("INSERT INTO freshness (subject, state, reasons, evaluated_at) VALUES (?, ?, ?, ?) "
                                 "ON CONFLICT(subject) DO UPDATE SET state = excluded.state, "
                                 "reasons = excluded.reasons, evaluated_at = excluded.evaluated_at",
                                 (s, r["state"], reasons, now))
                    if previous.get(s) != r["state"]:
                        conn.execute("INSERT INTO invalidation_event (at, subject, from_state, to_state, reasons) "
                                     "VALUES (?, ?, ?, ?, ?)", (now, s, previous.get(s), r["state"], reasons))
                        changes += 1
                for p, version in changed_projects.items():
                    conn.execute("INSERT INTO index_seen (project, index_version, evaluated_at) VALUES (?, ?, ?) "
                                 "ON CONFLICT(project) DO UPDATE SET index_version = excluded.index_version, "
                                 "evaluated_at = excluded.evaluated_at", (p, version, now))
                return {"projects": len(changed_projects), "subjects": len(subjects), "changes": changes}
        finally:
            conn.close()

    def events(self, subject: str | None = None, limit: int = 50) -> list[dict]:
        sql = "SELECT id, at, subject, from_state, to_state, reasons FROM invalidation_event"
        args: tuple = ()
        if subject:
            sql += " WHERE subject = ?"
            args = (subject,)
        sql += " ORDER BY id DESC LIMIT ?"
        conn = db.connect(self.path)
        try:
            cur = conn.execute(sql, (*args, max(1, min(int(limit), 200))))
            rows = [_row(cur, r) for r in cur.fetchall()]
        finally:
            conn.close()
        for r in rows:
            r["reasons"] = json.loads(r["reasons"])
        return rows


def memory_subject(memory_id: str, version: int) -> str:
    return f"memory:{memory_id}:{int(version)}"


class Binder:
    """Adaptador que el Memory Engine usa al proponer: liga contra el índice del proyecto
    que propone y guarda las ligaduras en la misma transacción."""

    def __init__(self, engine: InvalidationEngine, project: str):
        self.engine = engine
        self.project = project

    def bind(self, evidence: list[dict]) -> list[dict]:
        return self.engine.bind(self.project, evidence)

    def record(self, conn, memory_id: str, version: int, evidence: list[dict], now: int) -> None:
        self.engine.record(conn, memory_subject(memory_id, version), evidence, now)

