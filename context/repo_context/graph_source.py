"""Adaptadores de Valkey para el Graph Engine (Fase 6).

- `ValkeyGraphSource`: texto de los archivos de un proyecto, reconstruido a partir de los
  fragmentos que guarda `indexer._index_locked` (no lee el disco: el servicio no monta los repos).
- `ValkeyGraphProjection`: aristas entrantes por nodo bajo `repoctx:graph:v1:<proyecto>:<build>:in:<nodo>`,
  con el puntero `repoctx:graph:v1:<proyecto>:current`. Requiere el patrón `~repoctx:graph:v1:*` en
  la ACL de `repoctx`; usa solo comandos ya permitidos (SADD, SMEMBERS, SET, GET, SCAN, DEL).
- `ValkeyFactsCache`: hechos de extracción por archivo bajo `repoctx:graph:v1:_facts:<proyecto>:...`
  (mismo patrón de ACL; usa MGET, SET con EX, SCAN y DEL, ya permitidos).
"""
from __future__ import annotations

import hashlib
import json

from graph_engine.extract import FileFacts

from .index_reader import ValkeyIndexReader

GRAPH_PREFIX = "repoctx:graph:v1"
_GRAPH_EXTS = (".cs", ".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs", ".graphql", ".gql")
_BATCH = 500
_FACTS_TTL_S = 7 * 86_400


class ValkeyGraphSource(ValkeyIndexReader):
    def files(self, project: str) -> list[dict] | None:
        base = self._base(project)
        if base is None:
            return None
        client = self._redis()
        if client.get(base + "schema") is None:
            return None
        phs = list(client.smembers(base + "files"))
        metas = []
        for i in range(0, len(phs), _BATCH):
            pipe = client.pipeline(transaction=False)
            for ph in phs[i:i + _BATCH]:
                pipe.hgetall(base + "file:" + ph)
            metas.extend(pipe.execute())
        wanted = [m for m in metas if m and m.get("path", "").lower().endswith(_GRAPH_EXTS)]
        ids = [cid for m in wanted for cid in json.loads(m.get("chunks", "[]"))]
        chunks: dict[str, dict] = {}
        for i in range(0, len(ids), _BATCH):
            batch = ids[i:i + _BATCH]
            for cid, raw in zip(batch, client.mget([base + "chunk:" + c for c in batch])):
                if raw:
                    chunks[cid] = json.loads(raw)
        out = []
        for m in wanted:
            parts = sorted((chunks[c] for c in json.loads(m.get("chunks", "[]")) if c in chunks),
                           key=lambda c: c.get("start_line", 0))
            if not parts:
                continue
            out.append({"path": m["path"], "sha256": m.get("sha256"), "text": _rebuild(parts),
                        "is_test": bool(parts[0].get("is_test"))})
        return out


def _rebuild(parts: list[dict]) -> str:
    """Texto del archivo a partir de sus fragmentos, respetando la línea de inicio de cada uno
    (los solapamientos se sobrescriben con el mismo contenido)."""
    lines: list[str] = []
    for c in parts:
        start = max(int(c.get("start_line") or 1), 1) - 1
        body = (c.get("text") or "").split("\n")
        if len(lines) < start + len(body):
            lines.extend([""] * (start + len(body) - len(lines)))
        lines[start:start + len(body)] = body
    return "\n".join(lines)


class ValkeyGraphProjection(ValkeyIndexReader):
    @staticmethod
    def _key(project: str, *parts: str) -> str:
        return ":".join((GRAPH_PREFIX, project, *parts))

    def publish(self, project: str, build_id: str, incoming: dict[str, list[str]]) -> None:
        client = self._redis()
        items = list(incoming.items())
        for i in range(0, len(items), _BATCH):
            pipe = client.pipeline(transaction=False)
            for node, members in items[i:i + _BATCH]:
                pipe.sadd(self._key(project, build_id, "in", node), *members)
            pipe.execute()
        client.set(self._key(project, "current"), build_id)
        keep = self._key(project, build_id) + ":"
        stale = [k for k in client.scan_iter(match=self._key(project, "*"), count=1000)
                 if not k.startswith(keep) and k != self._key(project, "current")]
        for i in range(0, len(stale), _BATCH):
            client.delete(*stale[i:i + _BATCH])

    def drop(self, project: str) -> None:
        """Borra toda la proyección de un proyecto (puntero incluido)."""
        client = self._redis()
        keys = list(client.scan_iter(match=self._key(project, "*"), count=1000))
        for i in range(0, len(keys), _BATCH):
            client.delete(*keys[i:i + _BATCH])

    def incoming(self, project: str, build_id: str, node_ids: list[str]) -> dict[str, list[str]] | None:
        client = self._redis()
        if client.get(self._key(project, "current")) != build_id:
            return None                                   # proyección ausente o de otro build: usar SQLite
        pipe = client.pipeline(transaction=False)
        for n in node_ids:
            pipe.smembers(self._key(project, build_id, "in", n))
        return {n: list(m) for n, m in zip(node_ids, pipe.execute())}


class ValkeyFactsCache(ValkeyIndexReader):
    """Hechos de extracción por archivo, en `repoctx:graph:v1:_facts:<proyecto>:<versión>:<hash de ruta>`.

    `_facts` no puede ser un id de proyecto (los ids son slugs), así que `publish`/`drop` de la
    proyección nunca lo tocan. Cada entrada vale mientras coincidan `sha256` e `is_test`; la
    versión del extractor va en la clave y las entradas viejas caducan solas (TTL).
    """

    @staticmethod
    def _prefix(project: str) -> str:
        return ":".join((GRAPH_PREFIX, "_facts", project))

    def _key(self, project: str, version: str, path: str) -> str:
        return ":".join((self._prefix(project), version, hashlib.sha1(path.encode("utf-8")).hexdigest()[:20]))

    def get_many(self, project: str, version: str, files: list[dict]) -> dict[str, FileFacts]:
        client = self._redis()
        wanted = [f for f in files if f.get("sha256")]
        out: dict[str, FileFacts] = {}
        for i in range(0, len(wanted), _BATCH):
            batch = wanted[i:i + _BATCH]
            raws = client.mget([self._key(project, version, f["path"]) for f in batch])
            for f, raw in zip(batch, raws):
                facts = self._decode(raw, f)
                if facts is not None:
                    out[f["path"]] = facts
        return out

    @staticmethod
    def _decode(raw, file: dict) -> FileFacts | None:
        if not raw:
            return None
        try:
            entry = json.loads(raw)
            if entry["sha"] != file["sha256"] or entry["test"] != bool(file.get("is_test")):
                return None
            return FileFacts.from_dict(entry["facts"])
        except (ValueError, KeyError, TypeError):
            return None                                   # entrada corrupta o de otro formato: se vuelve a extraer

    def put_many(self, project: str, version: str, entries: list[tuple[dict, FileFacts]]) -> None:
        client = self._redis()
        for i in range(0, len(entries), _BATCH):
            pipe = client.pipeline(transaction=False)
            for f, facts in entries[i:i + _BATCH]:
                if not f.get("sha256"):
                    continue
                value = json.dumps({"sha": f["sha256"], "test": bool(f.get("is_test")), "facts": facts.to_dict()},
                                   ensure_ascii=False, separators=(",", ":"))
                pipe.set(self._key(project, version, f["path"]), value, ex=_FACTS_TTL_S)
            pipe.execute()

    def drop(self, project: str) -> None:
        client = self._redis()
        keys = list(client.scan_iter(match=self._prefix(project) + ":*", count=1000))
        for i in range(0, len(keys), _BATCH):
            client.delete(*keys[i:i + _BATCH])
