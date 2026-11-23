"""Pruebas de shared.db (Fase 2). Solo archivos temporales: sin Valkey ni red."""
import json
import os
import sqlite3
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from shared import config, db

ROOT = Path(__file__).resolve().parents[2]


def _mig(folder: Path, name: str, sql: str) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    f = folder / name
    f.write_text(sql, encoding="utf-8")
    return f


def _run(code: str, **env) -> subprocess.CompletedProcess:
    full = {**os.environ, **{k: str(v) for k, v in env.items()}}
    return subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=full,
                          capture_output=True, text=True, timeout=120)


@pytest.fixture
def base(tmp_path):
    return tmp_path / "context.db"


# --------------------------------------------------------------------------- #
# Conexión y transacciones
# --------------------------------------------------------------------------- #
def test_connect_aplica_los_pragma(base):
    conn = db.connect(base, busy_timeout_ms=1234)
    try:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert conn.execute("PRAGMA synchronous").fetchone()[0] == 2
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == 1234
        assert conn.isolation_level is None
    finally:
        conn.close()


def test_connect_sin_ruta_falla(monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", None)
    with pytest.raises(RuntimeError, match="REPO_CONTEXT_DB_PATH"):
        db.connect()


def test_connect_sin_create_no_crea_la_base(base):
    with pytest.raises(sqlite3.OperationalError):
        db.connect(base, create=False)
    assert not base.exists()


def test_write_tx_confirma_y_revierte(base):
    conn = db.connect(base)
    try:
        with db.write_tx(conn):
            conn.execute("CREATE TABLE t (n INTEGER)")
            conn.execute("INSERT INTO t VALUES (1)")
        with pytest.raises(ValueError):
            with db.write_tx(conn):
                conn.execute("INSERT INTO t VALUES (2)")
                raise ValueError("fallo")
        assert conn.execute("SELECT n FROM t").fetchall() == [(1,)]
        assert not conn.in_transaction
    finally:
        conn.close()


def test_write_tx_toma_el_bloqueo_al_empezar(base):
    a = db.connect(base)
    b = db.connect(base, busy_timeout_ms=50)
    try:
        with db.write_tx(a):
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                b.execute("BEGIN IMMEDIATE")
    finally:
        a.close()
        b.close()


def test_read_tx_ve_una_instantanea(base):
    a = db.connect(base)
    b = db.connect(base)
    try:
        with db.write_tx(a):
            a.execute("CREATE TABLE t (n INTEGER)")
        with db.read_tx(b):
            assert b.execute("SELECT COUNT(*) FROM t").fetchone()[0] == 0
            with db.write_tx(a):
                a.execute("INSERT INTO t VALUES (1)")
            assert b.execute("SELECT COUNT(*) FROM t").fetchone()[0] == 0
        assert b.execute("SELECT COUNT(*) FROM t").fetchone()[0] == 1
    finally:
        a.close()
        b.close()


# --------------------------------------------------------------------------- #
# Migraciones
# --------------------------------------------------------------------------- #
def test_migraciones_en_orden_e_idempotentes(base, tmp_path):
    migs = tmp_path / "m"
    _mig(migs, "0002_b.sql", "INSERT INTO a VALUES (2);\n")
    _mig(migs, "0001_a.sql", "-- tabla a\nCREATE TABLE a (n INTEGER);\nINSERT INTO a VALUES (1);\n")
    _mig(migs, "LEEME.md", "no es una migración")
    conn = db.connect(base)
    try:
        assert db.migrate(conn, migs) == [1, 2]
        assert db.migrate(conn, migs) == []
        assert conn.execute("SELECT n FROM a ORDER BY n").fetchall() == [(1,), (2,)]
        assert db.schema_version(conn) == 2
        assert db.migration_status(conn, migs) == {
            "applied": [1, 2], "pending": [], "mismatched": [], "unknown": []}
    finally:
        conn.close()


def test_sin_carpeta_de_migraciones_solo_crea_el_registro(base, tmp_path):
    conn = db.connect(base)
    try:
        assert db.migrate(conn, tmp_path / "no-existe") == []
        assert db.schema_version(conn) == 0
    finally:
        conn.close()


def test_migracion_rota_no_deja_estado_parcial(base, tmp_path):
    migs = tmp_path / "m"
    _mig(migs, "0001_a.sql", "CREATE TABLE a (n INTEGER);\nINSERT INTO no_existe VALUES (1);\n")
    conn = db.connect(base)
    try:
        with pytest.raises(sqlite3.OperationalError):
            db.migrate(conn, migs)
        assert conn.execute("SELECT name FROM sqlite_master WHERE name = 'a'").fetchone() is None
        assert db.schema_version(conn) == 0
        assert not conn.in_transaction
    finally:
        conn.close()


def test_sentencia_incompleta_es_un_error(base, tmp_path):
    migs = tmp_path / "m"
    _mig(migs, "0001_a.sql", "CREATE TABLE a (n INTEGER);\nINSERT INTO a VALUES (1)\n")
    conn = db.connect(base)
    try:
        with pytest.raises(db.MigrationError, match="incompleta"):
            db.migrate(conn, migs)
        assert conn.execute("SELECT name FROM sqlite_master WHERE name = 'a'").fetchone() is None
    finally:
        conn.close()


def test_trigger_con_varias_sentencias(base, tmp_path):
    migs = tmp_path / "m"
    _mig(migs, "0001_a.sql",
         "CREATE TABLE a (n INTEGER);\nCREATE TABLE log (n INTEGER);\n"
         "CREATE TRIGGER t AFTER INSERT ON a BEGIN\n"
         "    INSERT INTO log VALUES (NEW.n);\n    INSERT INTO log VALUES (NEW.n * 10);\nEND;\n")
    conn = db.connect(base)
    try:
        db.migrate(conn, migs)
        conn.execute("INSERT INTO a VALUES (3)")
        assert conn.execute("SELECT n FROM log ORDER BY n").fetchall() == [(3,), (30,)]
    finally:
        conn.close()


def test_checksum_alterado_impide_migrar(base, tmp_path):
    migs = tmp_path / "m"
    f = _mig(migs, "0001_a.sql", "CREATE TABLE a (n INTEGER);\n")
    conn = db.connect(base)
    try:
        db.migrate(conn, migs)
        f.write_text("CREATE TABLE a (n INTEGER, m INTEGER);\n", encoding="utf-8")
        assert db.migration_status(conn, migs)["mismatched"] == [1]
        with pytest.raises(db.MigrationError, match="cambió"):
            db.migrate(conn, migs)
    finally:
        conn.close()


def test_finales_de_linea_no_cambian_el_checksum(tmp_path):
    a = _mig(tmp_path / "lf", "0001_a.sql", "CREATE TABLE a (n INTEGER);\nSELECT 1;\n")
    b = tmp_path / "crlf"
    b.mkdir()
    (b / "0001_a.sql").write_bytes(b"CREATE TABLE a (n INTEGER);\r\nSELECT 1;\r\n")
    assert db.discover(a.parent)[0].checksum == db.discover(b)[0].checksum


def test_version_desconocida_impide_migrar(base, tmp_path):
    migs = tmp_path / "m"
    f = _mig(migs, "0001_a.sql", "CREATE TABLE a (n INTEGER);\n")
    conn = db.connect(base)
    try:
        db.migrate(conn, migs)
        f.unlink()
        assert db.migration_status(conn, migs)["unknown"] == [1]
        with pytest.raises(db.MigrationError, match="no conoce"):
            db.migrate(conn, migs)
    finally:
        conn.close()


@pytest.mark.parametrize("nombres", [["1_a.sql"], ["0001_A.sql"], ["0001_a.sql", "0001_b.sql"]])
def test_nombres_invalidos_o_duplicados(tmp_path, nombres):
    for n in nombres:
        _mig(tmp_path, n, "SELECT 1;\n")
    with pytest.raises(db.MigrationError):
        db.discover(tmp_path)


def test_procesos_concurrentes_aplican_cada_migracion_una_vez(base, tmp_path):
    migs = tmp_path / "m"
    _mig(migs, "0001_a.sql", "CREATE TABLE a (n INTEGER);\nINSERT INTO a VALUES (1);\n")
    _mig(migs, "0002_b.sql", "INSERT INTO a VALUES (2);\n")
    code = (f"from shared import db\nc = db.connect({str(base)!r}, busy_timeout_ms=30000)\n"
            f"print(db.migrate(c, {str(migs)!r}))\nc.close()\n")
    full = {**os.environ}
    procs = [subprocess.Popen([sys.executable, "-c", code], cwd=ROOT, env=full,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
             for _ in range(4)]
    outs = [p.communicate(timeout=120) for p in procs]
    assert all(p.returncode == 0 for p in procs), outs
    conn = db.connect(base)
    try:
        assert conn.execute("SELECT n FROM a ORDER BY n").fetchall() == [(1,), (2,)]
        assert conn.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()[0] == 2
    finally:
        conn.close()


# --------------------------------------------------------------------------- #
# Concurrencia, integridad y backup
# --------------------------------------------------------------------------- #
def test_escritores_concurrentes_sin_perdidas(base):
    conn = db.connect(base)
    with db.write_tx(conn):
        conn.execute("CREATE TABLE t (src TEXT, n INTEGER)")
    conn.close()
    n = 200
    code = (f"from shared import db\nc = db.connect({str(base)!r}, busy_timeout_ms=30000)\n"
            f"for i in range({n}):\n"
            f"    with db.write_tx(c):\n"
            f"        c.execute(\"INSERT INTO t VALUES ('p', ?)\", (i,))\nc.close()\n")
    procs = [subprocess.Popen([sys.executable, "-c", code], cwd=ROOT,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
             for _ in range(2)]
    errors = []

    def writer(k):
        try:
            c = db.connect(base, busy_timeout_ms=30000)
            for i in range(n):
                with db.write_tx(c):
                    c.execute("INSERT INTO t VALUES (?, ?)", (f"h{k}", i))
            c.close()
        except Exception as exc:  # noqa: BLE001
            errors.append(repr(exc))

    threads = [threading.Thread(target=writer, args=(k,)) for k in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    outs = [p.communicate(timeout=120) for p in procs]
    assert errors == []
    assert all(p.returncode == 0 for p in procs), outs
    conn = db.connect(base)
    try:
        assert conn.execute("SELECT COUNT(*) FROM t").fetchone()[0] == 6 * n
        assert db.integrity(conn) == ["ok"]
    finally:
        conn.close()


def test_init_migra_y_devuelve_la_version(base, tmp_path):
    migs = tmp_path / "m"
    _mig(migs, "0001_a.sql", "CREATE TABLE a (n INTEGER);\n")
    assert db.init(base, migs) == {"applied": [1], "schema_version": 1}
    assert db.init(base, migs) == {"applied": [], "schema_version": 1}


def test_backup_es_integro_y_de_un_solo_archivo(base, tmp_path):
    migs = tmp_path / "m"
    _mig(migs, "0001_a.sql", "CREATE TABLE a (n INTEGER);\n")
    db.init(base, migs)
    conn = db.connect(base)
    with db.write_tx(conn):
        conn.executemany("INSERT INTO a VALUES (?)", [(i,) for i in range(1000)])
    dest = tmp_path / "backup" / "context.db"
    out = db.backup_to(dest, base)
    conn.close()
    assert out["integrity"] == "ok" and out["schema_version"] == 1
    assert out["bytes"] == dest.stat().st_size
    assert not dest.with_name("context.db.tmp").exists()
    copy = sqlite3.connect(dest)
    try:
        assert copy.execute("PRAGMA journal_mode").fetchone()[0] == "delete"
        assert copy.execute("SELECT COUNT(*) FROM a").fetchone()[0] == 1000
    finally:
        copy.close()


def test_backup_de_base_inexistente_falla_sin_crearla(base, tmp_path):
    with pytest.raises(sqlite3.OperationalError):
        db.backup_to(tmp_path / "copia.db", base)
    assert not base.exists()


# --------------------------------------------------------------------------- #
# CLI y aislamiento del host
# --------------------------------------------------------------------------- #
def test_cli_check_sin_base_falla_y_no_la_crea(base):
    r = _run("import sys\nfrom shared.__main__ import main\nsys.exit(main(['check']))",
             REPO_CONTEXT_DB_PATH=base)
    assert r.returncode == 1
    assert json.loads(r.stdout) == {"path": str(base), "exists": False, "ok": False}
    assert not base.exists()


def test_cli_migrate_check_y_backup(base, tmp_path):
    migs = tmp_path / "m"
    _mig(migs, "0001_a.sql", "CREATE TABLE a (n INTEGER);\n")
    env = {"REPO_CONTEXT_DB_PATH": base, "REPO_CONTEXT_MIGRATIONS_DIR": migs}
    call = "import sys\nfrom shared.__main__ import main\nsys.exit(main({}))"
    r = _run(call.format(["migrate"]), **env)
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout) == {"applied": [1], "schema_version": 1}
    r = _run(call.format(["check"]), **env)
    out = json.loads(r.stdout)
    assert r.returncode == 0 and out["ok"] and out["integrity"] == ["ok"]
    _mig(migs, "0002_b.sql", "SELECT 1;\n")
    r = _run(call.format(["check"]), **env)
    assert r.returncode == 1 and json.loads(r.stdout)["migrations"]["pending"] == [2]
    r = _run(call.format(["backup", str(tmp_path / "copia.db")]), **env)
    assert r.returncode == 0 and json.loads(r.stdout)["integrity"] == "ok"


def test_sin_ruta_importar_el_servicio_no_crea_archivos(tmp_path):
    code = (f"import os, sys\nsys.path.insert(0, {str(ROOT)!r})\nos.chdir(os.environ['DESTINO'])\n"
            "import shared.config, shared.db, repo_context.mcp_server\n"
            "assert shared.config.DB_PATH is None\n"
            "print(sorted(os.listdir('.')))")
    env = {k: v for k, v in os.environ.items() if k != "REPO_CONTEXT_DB_PATH"}
    env.update(DESTINO=str(tmp_path), VALKEY_URL="redis://127.0.0.1:1/0")
    r = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env,
                       capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "[]"
