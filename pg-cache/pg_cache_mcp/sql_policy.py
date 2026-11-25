"""Política de solo lectura para el SQL que recibe pg_query.

Seguridad (defensa en profundidad):
  1. Una sola sentencia que empieza por SELECT o WITH (CTE, JOIN, subconsultas, etc.).
     Se analiza el SQL sin literales ni identificadores entrecomillados y se rechazan:
     comentarios, DML/DDL/DCL (insert, update, delete, merge, create, alter, drop,
     truncate, grant, revoke, copy, vacuum, lock), SELECT INTO, FOR UPDATE/SHARE,
     funciones peligrosas (lectura de archivos, dblink, set_config, locks, pg_sleep,
     terminate/cancel backend, secuencias...) y catálogos con credenciales.
  2. La transacción se abre en modo READ ONLY (ver core): PostgreSQL rechaza cualquier escritura.
  3. statement_timeout acota consultas pesadas; el resultado se limita a MAX_ROWS filas.
  4. Se recomienda además un rol de BD con solo GRANT SELECT.
"""
from __future__ import annotations

import re

from . import config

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


class QueryRejected(ValueError):
    """La sentencia no cumple la política de solo lectura."""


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
