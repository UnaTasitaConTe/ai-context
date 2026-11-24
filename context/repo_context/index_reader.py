"""Lector del índice de repositorios para el Invalidation Engine (Fase 5).

Implementa `invalidation_engine.IndexReader` sobre las claves que escribe
`indexer._index_locked`: `<prefijo>:<repo_id>:file:<path_hash>` (campo `sha256`) e
`index_version`. Solo lee (HGETALL y GET, permitidos al usuario `repoctx`).
"""
from __future__ import annotations

import json
import threading
from pathlib import Path

from redis import Redis

from . import config, registry
from .paths import PREFIX, path_hash, repo_id


def _normalize(path: str) -> str:
    p = path.strip().replace("\\", "/")
    while p.startswith("./"):
        p = p[2:]
    return p.lstrip("/")


class ValkeyIndexReader:
    def __init__(self, client: Redis | None = None):
        self._client = client
        self._lock = threading.Lock()

    def _redis(self) -> Redis:
        with self._lock:
            if self._client is None:
                self._client = Redis.from_url(config.VALKEY_URL, decode_responses=True,
                                              socket_timeout=5, socket_connect_timeout=5)
            return self._client

    @staticmethod
    def _base(project: str) -> str | None:
        p = next((x for x in registry.list_projects() if x.get("id") == project), None)
        if not p or not p.get("enabled", True):
            return None
        return f"{PREFIX}:{repo_id(Path(p['root']))}:"

    def lookup(self, project: str, paths: list[str]) -> dict[str, dict] | None:
        base = self._base(project)
        if base is None:
            return None
        client = self._redis()
        if client.get(base + "schema") is None:
            return None
        rels = [_normalize(p) for p in paths]
        pipe = client.pipeline(transaction=False)
        for rel in rels:
            pipe.hgetall(base + "file:" + path_hash(rel))
        out = {}
        for rel, meta in zip(rels, pipe.execute()):
            if meta and meta.get("sha256") and meta.get("path"):
                out[rel.lower()] = {"path": meta["path"], "sha256": meta["sha256"]}
        return out

    def chunks(self, project: str, path: str) -> list[dict] | None:
        """Fragmentos del archivo en el índice: [{start_line, end_line, text}] (Fase 9)."""
        base = self._base(project)
        if base is None:
            return None
        client = self._redis()
        meta = client.hgetall(base + "file:" + path_hash(_normalize(path)))
        if not meta:
            return None
        ids = json.loads(meta.get("chunks", "[]"))
        out = []
        for raw in (client.mget([base + "chunk:" + c for c in ids]) if ids else []):
            if raw:
                c = json.loads(raw)
                out.append({"start_line": c.get("start_line"), "end_line": c.get("end_line"),
                            "text": c.get("text") or ""})
        return out

    def index_version(self, project: str) -> str | None:
        base = self._base(project)
        if base is None:
            return None
        return self._redis().get(base + "index_version")
