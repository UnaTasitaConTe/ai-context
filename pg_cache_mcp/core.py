"""Lógica cache-aside: Valkey (HIT <1 ms) -> PostgreSQL (MISS) -> Valkey con TTL.

Seguridad (defensa en profundidad):
  1. Una sola sentencia que empieza por SELECT o WITH (CTE, JOIN, subconsultas, etc.).
     Se analiza el SQL sin literales ni identificadores entrecomillados y se rechazan:
     comentarios, DML/DDL/DCL (insert, update, delete, merge, create, alter, drop,
     truncate, grant, revoke, copy, vacuum, lock), SELECT INTO, FOR UPDATE/SHARE,
     funciones peligrosas (lectura de archivos, dblink, set_config, locks, pg_sleep,
     terminate/cancel backend, secuencias...) y catálogos con credenciales.
  2. La transacción se abre en modo READ ONLY: PostgreSQL rechaza cualquier escritura.
  3. statement_timeout acota consultas pesadas; el resultado se limita a MAX_ROWS filas.
  4. Se recomienda además un rol de BD con solo GRANT SELECT.
Si Valkey falla, se degrada a consultar PostgreSQL directamente (fail-open).
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
from typing import Any

import redis

from . import config

log = logging.getLogger("pg_cache_mcp")

_ALLOWED_START = re.compile(r"^\s*(select|with)\b", re.IGNORECASE)

# Literales y identificadores entrecomillados se vacían antes de analizar.
_LITERALS = re.compile(
    r"""'(?:[^']|'')*'"""            # cadenas '...'
    r"""|\$([A-Za-z_]*)\$.*?\$\1\$"""  # dollar-quoted
    r"""|"(?:[^"]|"")*\"""",          # identificadores "..."
    re.DOTALL)
_ESCAPE_STRING = re.compile(r"\b[eE]\s*'")
_FORBIDDEN_WORDS = re.compile(
    r"\b(insert|update|delete|merge|into|create|alter|drop|truncate|grant|revoke|"
    r"copy|vacuum|lock|reindex|cluster|refresh)\b"
    r"|\bfor\s+(update|share|no\s+key|key\s+share)\b", re.IGNORECASE)
_FORBIDDEN_FUNCS = re.compile(
    r"\b(pg_read_\w+|pg_ls_\w+|pg_stat_file|pg_file_\w+|pg_logdir_ls|lo_\w+|lowrite|loread|"
    r"dblink\w*|set_config|current_setting|pg_terminate_backend|pg_cancel_backend|"
    r"pg_reload_conf|pg_rotate_logfile|pg_sleep\w*|nextval|setval|currval|"
    r"pg_(try_)?advisory\w+|pg_create_\w+|pg_drop_\w+|pg_switch_wal|pg_promote|"
    r"pg_(start|stop)_backup|pg_backup\w*|query_to_xml\w*|table_to_xml\w*|"
    r"schema_to_xml\w*|database_to_xml\w*|cursor_to_xml)\s*\(", re.IGNORECASE)
_FORBIDDEN_RELS = re.compile(
    r"\b(pg_authid|pg_shadow|pg_auth_members|pg_user_mappings?|pg_largeobject\w*|"
    r"pg_hba_file_rules|pg_file_settings|pg_settings|pg_stat_activity|pg_stat_ssl|"
    r"pg_stat_replication)\b", re.IGNORECASE)
_WS = re.compile(r"\s+")

_valkey: redis.Redis | None = None


class QueryRejected(ValueError):
    """La sentencia no cumple la política de solo lectura."""


def valkey() -> redis.Redis | None:
    global _valkey
    if _valkey is None and config.VALKEY_URL:
        _valkey = redis.Redis.from_url(
            config.VALKEY_URL, decode_responses=True,
            socket_connect_timeout=2, socket_timeout=2)
    return _valkey


def validate_sql(sql: str) -> str:
    """Devuelve el SQL (sin ';' final) o lanza QueryRejected. Solo lectura."""
    if not isinstance(sql, str) or not sql.strip():
        raise QueryRejected("'sql' no puede estar vacío.")
    if len(sql) > config.MAX_SQL_CHARS:
        raise QueryRejected(f"'sql' excede {config.MAX_SQL_CHARS} caracteres.")
    stmt = sql.strip().rstrip(";").strip()
    if _ESCAPE_STRING.search(stmt):
        raise QueryRejected("No se permiten cadenas de escape E'...'. Use cadenas normales.")
    code = _LITERALS.sub("''", stmt)  # sin contenido de literales
    if "--" in code or "/*" in code:
        raise QueryRejected("No se permiten comentarios SQL.")
    if ";" in code:
        raise QueryRejected("Solo se permite una sentencia (sin ';' intermedios).")
    if not _ALLOWED_START.match(code):
        raise QueryRejected("Solo se permiten consultas de lectura: SELECT o WITH (CTE).")
    m = _FORBIDDEN_WORDS.search(code)
    if m:
        raise QueryRejected(f"Operación no permitida (solo lectura): {m.group(0).upper()}.")
    m = _FORBIDDEN_FUNCS.search(code) or _FORBIDDEN_RELS.search(code)
    if m:
        raise QueryRejected("Función u objeto de sistema no permitido por seguridad: "
                            f"{m.group(1).lower()}.")
    return stmt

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


def cache_key(alias: str, sql: str, params: list | None) -> str:
    """Clave: <prefijo>:sql:<alias>:<sha256 de SQL normalizado + params>."""
    canon = _WS.sub(" ", sql).strip() + "|" + json.dumps(params or [], sort_keys=True, default=str)
    return f"{config.KEY_PREFIX}:sql:{alias}:{hashlib.sha256(canon.encode()).hexdigest()[:32]}"


def _bump(counter: str) -> None:
    try:
        v = valkey()
        if v:
            v.incr(f"{config.KEY_PREFIX}:stats:{counter}")
    except Exception:
        pass


def _query_postgres(dsn: str, sql: str, params: list | None, max_rows: int) -> dict[str, Any]:
    import psycopg
    from psycopg.rows import dict_row
    from psycopg.types.string import TextLoader

    with psycopg.connect(dsn, row_factory=dict_row, connect_timeout=5,
                         options=f"-c statement_timeout={config.STATEMENT_TIMEOUT_MS}") as conn:
        conn.read_only = True  # BEGIN READ ONLY
        # Fechas como texto: tolera 'infinity'/'-infinity' y el resultado va a JSON igualmente.
        for t in ("timestamptz", "timestamp", "date"):
            conn.adapters.register_loader(t, TextLoader)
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
                _bump("hit")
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
                _bump("miss")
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


def stats() -> dict[str, Any]:
    v = valkey()
    if v is None:
        return {"status": "error", "message": "Valkey no configurado."}
    hit = int(v.get(f"{config.KEY_PREFIX}:stats:hit") or 0)
    miss = int(v.get(f"{config.KEY_PREFIX}:stats:miss") or 0)
    total = hit + miss
    return {"status": "ok", "hits": hit, "misses": miss,
            "hit_ratio": round(hit / total, 3) if total else None}
