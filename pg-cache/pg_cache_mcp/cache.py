"""Caché de resultados en Valkey: cliente, claves y contadores de aciertos."""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any

import redis

from . import config

_WS = re.compile(r"\s+")

_valkey: redis.Redis | None = None


def valkey() -> redis.Redis | None:
    global _valkey
    if _valkey is None and config.VALKEY_URL:
        _valkey = redis.Redis.from_url(
            config.VALKEY_URL, decode_responses=True,
            socket_connect_timeout=2, socket_timeout=2)
    return _valkey


def cache_key(alias: str, sql: str, params: list | None) -> str:
    """Clave: <prefijo>:sql:<alias>:<sha256 de SQL normalizado + params>."""
    canon = _WS.sub(" ", sql).strip() + "|" + json.dumps(params or [], sort_keys=True, default=str)
    return f"{config.KEY_PREFIX}:sql:{alias}:{hashlib.sha256(canon.encode()).hexdigest()[:32]}"


def bump(counter: str) -> None:
    try:
        v = valkey()
        if v:
            v.incr(f"{config.KEY_PREFIX}:stats:{counter}")
    except Exception:
        pass


def stats() -> dict[str, Any]:
    v = valkey()
    if v is None:
        return {"status": "error", "message": "Valkey no configurado."}
    hit = int(v.get(f"{config.KEY_PREFIX}:stats:hit") or 0)
    miss = int(v.get(f"{config.KEY_PREFIX}:stats:miss") or 0)
    total = hit + miss
    return {"status": "ok", "hits": hit, "misses": miss,
            "hit_ratio": round(hit / total, 3) if total else None}
