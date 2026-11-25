"""Lógica cache-aside: Valkey (HIT <1 ms) -> PostgreSQL (MISS) -> Valkey con TTL.

La política de solo lectura del SQL vive en `sql_policy`; la caché, en `cache`.
La transacción se abre en modo READ ONLY y statement_timeout acota consultas pesadas.
Si Valkey falla, se degrada a consultar PostgreSQL directamente (fail-open).
"""
from __future__ import annotations

import json
import logging
import threading
from typing import Any

from . import config
from .cache import bump, cache_key, valkey
from .sql_policy import QueryRejected, validate_sql

__all__ = ["QueryRejected", "validate_sql", "resolve_db", "run_query", "invalidate"]

log = logging.getLogger("pg_cache_mcp")

_pools: dict[str, Any] = {}
_pools_lock = threading.Lock()


def resolve_db(database: str | None) -> tuple[str, str]:
    """Devuelve (alias, dsn). Sin alias solo es válido si hay una única base."""
    dbs = config.databases()
    if not dbs:
        raise QueryRejected("No hay bases configuradas: defina PG_MCP_DSN_<ALIAS> en .env.")
    if not database:
        if len(dbs) == 1:
            return next(iter(dbs.items()))
        raise QueryRejected(f"Indique `database`. Disponibles: {sorted(dbs)}")
    alias = database.strip().lower()
    if alias not in dbs:
        raise QueryRejected(f"Base desconocida {database!r}. Disponibles: {sorted(dbs)}")
    return alias, dbs[alias]


def _configure_conn(conn: Any) -> None:
    """Se ejecuta una vez por conexión nueva del pool."""
    from psycopg.types.string import TextLoader

    conn.read_only = True  # BEGIN READ ONLY
    # Fechas como texto: tolera 'infinity'/'-infinity' y el resultado va a JSON igualmente.
    for t in ("timestamptz", "timestamp", "date"):
        conn.adapters.register_loader(t, TextLoader)


def _pool(dsn: str) -> Any:
    """Pool por DSN: evita pagar TCP + TLS + login en cada consulta."""
    pool = _pools.get(dsn)
    if pool is None:
        from psycopg.rows import dict_row
        from psycopg_pool import ConnectionPool

        with _pools_lock:
            pool = _pools.get(dsn)
            if pool is None:
                pool = ConnectionPool(
                    dsn, min_size=config.POOL_MIN_SIZE, max_size=config.POOL_MAX_SIZE,
                    timeout=5, max_idle=config.POOL_MAX_IDLE_S, max_lifetime=config.POOL_MAX_LIFETIME_S,
                    check=ConnectionPool.check_connection, configure=_configure_conn,
                    kwargs={"row_factory": dict_row, "connect_timeout": 5,
                            "options": f"-c statement_timeout={config.STATEMENT_TIMEOUT_MS}"},
                    open=True)
                _pools[dsn] = pool
    return pool


def _query_postgres(dsn: str, sql: str, params: list | None, max_rows: int) -> dict[str, Any]:
    with _pool(dsn).connection() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, params or None)
            rows = cur.fetchmany(max_rows + 1)
    truncated = len(rows) > max_rows
    return {"rows": rows[:max_rows], "row_count": min(len(rows), max_rows), "truncated": truncated}


def run_query(sql: str, params: list | None = None, ttl: int | None = None,
              max_rows: int | None = None, refresh: bool = False,
              database: str | None = None) -> dict[str, Any]:
    stmt = validate_sql(sql)
    alias, dsn = resolve_db(database)
    ttl = max(1, min(int(ttl if ttl is not None else config.DEFAULT_TTL), config.MAX_TTL))
    max_rows = max(1, min(int(max_rows or config.MAX_ROWS), config.MAX_ROWS))
    key = cache_key(alias, stmt, params) + f":{max_rows}"

    v = valkey()
    cache_state = "bypass"
    if v is not None and not refresh:
        try:
            hit = v.get(key)
            if hit is not None:
                bump("hit")
                return {"status": "ok", "database": alias, "cache": "hit", "key": key, **json.loads(hit)}
            cache_state = "miss"
        except Exception:
            log.warning("Valkey no disponible en lectura; se consulta PostgreSQL.", exc_info=True)
    elif v is not None:
        cache_state = "refresh"

    result = _query_postgres(dsn, stmt, params, max_rows)
    payload = json.dumps(result, ensure_ascii=False, default=str)

    if v is not None and cache_state != "bypass":
        if len(payload.encode()) <= config.MAX_CACHE_BYTES:
            try:
                v.set(key, payload, ex=ttl)
                bump("miss")
            except Exception:
                log.warning("No se pudo escribir en Valkey.", exc_info=True)
                cache_state = "bypass"
        else:
            cache_state = "too_large"
    return {"status": "ok", "database": alias, "cache": cache_state, "key": key, "ttl": ttl, **json.loads(payload)}


def invalidate(sql: str | None = None, params: list | None = None,
               database: str | None = None) -> dict[str, Any]:
    """Borra una consulta concreta (sql) o TODA la caché de resultados del MCP."""
    v = valkey()
    if v is None:
        return {"status": "error", "message": "Valkey no configurado."}
    if sql:
        stmt = validate_sql(sql)
        alias, _ = resolve_db(database)
        prefix = cache_key(alias, stmt, params)
        deleted = sum(v.delete(k) for k in v.scan_iter(match=prefix + ":*", count=200))
        return {"status": "ok", "deleted": deleted}
    deleted = 0
    scope = database.strip().lower() if database else "*"
    for k in v.scan_iter(match=f"{config.KEY_PREFIX}:sql:{scope}:*", count=500):
        deleted += v.delete(k)
    return {"status": "ok", "deleted": deleted}
