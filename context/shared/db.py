"""Acceso a SQLite: conexión, transacciones, migraciones, backup e integridad.

Reglas (docs/fase2-plan.md, sección 3):
- WAL, synchronous=FULL, foreign_keys=ON y busy_timeout en cada conexión.
- Transacciones explícitas (`isolation_level=None`); escrituras con BEGIN IMMEDIATE.
- Una conexión por hilo u operación: nunca se comparte entre hilos.
- Varios escritores posibles (hilos del servicio, `docker exec`, procesos futuros).
"""
from __future__ import annotations

import hashlib
import os
import re
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from . import config

_MIGRATION_RE = re.compile(r"^(\d{4})_([a-z0-9_]+)\.sql$")

_SCHEMA_MIGRATIONS = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version    INTEGER PRIMARY KEY,
    name       TEXT NOT NULL,
    checksum   TEXT NOT NULL,
    applied_at TEXT NOT NULL
)
"""


class MigrationError(RuntimeError):
    """Migraciones inconsistentes: el servicio no debe arrancar."""


# --------------------------------------------------------------------------- #
# Conexión y transacciones
# --------------------------------------------------------------------------- #
def connect(path: str | os.PathLike | None = None, *, create: bool = True,
            busy_timeout_ms: int | None = None) -> sqlite3.Connection:
    """Abre la base con los PRAGMA obligatorios. Con `create=False` falla si no existe."""
    path = path or config.DB_PATH
    if not path:
        raise RuntimeError("REPO_CONTEXT_DB_PATH no está definido.")
    ms = config.DB_BUSY_TIMEOUT_MS if busy_timeout_ms is None else int(busy_timeout_ms)
    if create:
        conn = sqlite3.connect(str(path), timeout=ms / 1000, isolation_level=None)
    else:
        uri = Path(path).resolve().as_uri() + "?mode=rw"
        conn = sqlite3.connect(uri, uri=True, timeout=ms / 1000, isolation_level=None)
    try:
        conn.execute(f"PRAGMA busy_timeout={ms}")
        mode = conn.execute("PRAGMA journal_mode=WAL").fetchone()[0]
        if str(mode).lower() != "wal":
            raise RuntimeError(f"No se pudo activar WAL (journal_mode={mode}).")
        conn.execute("PRAGMA synchronous=FULL")
        conn.execute("PRAGMA foreign_keys=ON")
    except BaseException:
        conn.close()
        raise
    return conn


@contextmanager
def _tx(conn: sqlite3.Connection, begin: str):
    conn.execute(begin)
    try:
        yield conn
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    else:
        conn.execute("COMMIT")


def write_tx(conn: sqlite3.Connection):
    """Transacción de escritura: toma el bloqueo de escritura al empezar."""
    return _tx(conn, "BEGIN IMMEDIATE")


def read_tx(conn: sqlite3.Connection):
    """Transacción de lectura: instantánea coherente entre varias consultas."""
    return _tx(conn, "BEGIN")


# --------------------------------------------------------------------------- #
# Migraciones
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    checksum: str
    sql: str


def _checksum(sql: str) -> str:
    # Se normalizan los finales de línea: el checkout de Windows no altera el hash.
    return hashlib.sha256(sql.replace("\r\n", "\n").encode("utf-8")).hexdigest()


def discover(migrations_dir: str | os.PathLike | None = None) -> list[Migration]:
    """Migraciones `NNNN_<nombre>.sql` ordenadas. Un `.sql` mal nombrado es un error."""
    folder = Path(migrations_dir or config.MIGRATIONS_DIR)
    if not folder.is_dir():
        return []
    found: dict[int, Migration] = {}
    for f in sorted(folder.glob("*.sql")):
        m = _MIGRATION_RE.match(f.name)
        if not m:
            raise MigrationError(f"Nombre de migración inválido: {f.name}")
        version = int(m.group(1))
        if version in found:
            raise MigrationError(f"Versión de migración duplicada: {version}")
        sql = f.read_text(encoding="utf-8")
        found[version] = Migration(version, m.group(2), _checksum(sql), sql)
    return [found[v] for v in sorted(found)]


def _statements(sql: str):
    """Divide un script en sentencias completas sin `executescript`, que haría
    COMMIT implícito y rompería la atomicidad de la migración."""
    buf = ""
    for line in sql.replace("\r\n", "\n").splitlines(keepends=True):
        buf += line
        if sqlite3.complete_statement(buf):
            yield buf.strip()
            buf = ""
    rest = [ln for ln in buf.splitlines() if ln.strip() and not ln.strip().startswith("--")]
    if rest:
        raise MigrationError("La migración termina con una sentencia incompleta.")


def _applied(conn: sqlite3.Connection) -> dict[int, str]:
    return dict(conn.execute("SELECT version, checksum FROM schema_migrations"))


def migration_status(conn: sqlite3.Connection,
                     migrations_dir: str | os.PathLike | None = None) -> dict:
    """Estado sin modificar nada (para `doctor`)."""
    has_table = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='schema_migrations'"
    ).fetchone()
    applied = _applied(conn) if has_table else {}
    files = {m.version: m for m in discover(migrations_dir)}
    return {
        "applied": sorted(applied),
        "pending": sorted(v for v in files if v not in applied),
        "mismatched": sorted(v for v, c in applied.items() if v in files and files[v].checksum != c),
        "unknown": sorted(v for v in applied if v not in files),
    }


def migrate(conn: sqlite3.Connection,
            migrations_dir: str | os.PathLike | None = None) -> list[int]:
    """Aplica las migraciones pendientes, cada una en su propia transacción
    BEGIN IMMEDIATE: varios procesos a la vez no aplican dos veces la misma.
    Devuelve las versiones aplicadas por esta llamada."""
    migrations = discover(migrations_dir)
    with write_tx(conn):
        conn.execute(_SCHEMA_MIGRATIONS)
        unknown = sorted(set(_applied(conn)) - {m.version for m in migrations})
    if unknown:
        raise MigrationError(f"La base tiene migraciones que el código no conoce: {unknown}")
    done = []
    for m in migrations:
        with write_tx(conn):
            row = conn.execute("SELECT checksum FROM schema_migrations WHERE version = ?",
                               (m.version,)).fetchone()
            if row:
                if row[0] != m.checksum:
                    raise MigrationError(
                        f"La migración {m.version:04d}_{m.name} cambió después de aplicarse.")
                continue
            for stmt in _statements(m.sql):
                conn.execute(stmt)
            conn.execute(
                "INSERT INTO schema_migrations (version, name, checksum, applied_at) "
                "VALUES (?, ?, ?, ?)",
                (m.version, m.name, m.checksum,
                 datetime.now(timezone.utc).isoformat(timespec="seconds")))
            done.append(m.version)
    return done


# --------------------------------------------------------------------------- #
# Integridad, arranque y backup
# --------------------------------------------------------------------------- #
def integrity(conn: sqlite3.Connection, quick: bool = False) -> list[str]:
    """Resultado de integrity_check (o quick_check); ['ok'] si la base está bien."""
    pragma = "quick_check" if quick else "integrity_check"
    return [r[0] for r in conn.execute(f"PRAGMA {pragma}")]


def init(path: str | os.PathLike | None = None,
         migrations_dir: str | os.PathLike | None = None) -> dict:
    """Arranque del servicio: abre, comprueba y migra. Lanza excepción si algo falla."""
    conn = connect(path)
    try:
        check = integrity(conn, quick=True)
        if check != ["ok"]:
            raise RuntimeError(f"quick_check falló: {check[:5]}")
        applied = migrate(conn, migrations_dir)
        return {"applied": applied, "schema_version": schema_version(conn)}
    finally:
        conn.close()


def schema_version(conn: sqlite3.Connection) -> int:
    row = conn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()
    return int(row[0] or 0)


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def backup_to(dest: str | os.PathLike, path: str | os.PathLike | None = None) -> dict:
    """Copia coherente con la API de backup de SQLite (admite escritores en curso).
    El resultado es un único archivo en modo `delete` (sin -wal) y se escribe de forma
    atómica (archivo temporal y `os.replace`)."""
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".tmp")
    if tmp.exists():
        tmp.unlink()
    src = connect(path, create=False)
    try:
        dst = sqlite3.connect(str(tmp), isolation_level=None)
        try:
            src.backup(dst)
            dst.execute("PRAGMA journal_mode=DELETE")
            check = integrity(dst)
            has_table = dst.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='schema_migrations'"
            ).fetchone()
            version = schema_version(dst) if has_table else 0
        finally:
            dst.close()
    finally:
        src.close()
    if check != ["ok"]:
        tmp.unlink()
        raise RuntimeError(f"La copia no supera integrity_check: {check[:5]}")
    os.replace(tmp, dest)
    return {"path": str(dest), "bytes": dest.stat().st_size, "sha256": _sha256_file(dest),
            "integrity": "ok", "schema_version": version}
