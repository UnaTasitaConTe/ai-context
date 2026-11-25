import pytest

pytest.importorskip("psycopg_pool")

from pg_cache_mcp import core


class _FakeConn:
    def __init__(self):
        self.read_only = False
        self.loaders = []
        self.adapters = self

    def register_loader(self, oid, loader):
        self.loaders.append(oid)


def test_pool_se_reutiliza_por_dsn(monkeypatch):
    creados = []

    class FakePool:
        check_connection = staticmethod(lambda conn: None)

        def __init__(self, dsn, **kwargs):
            creados.append((dsn, kwargs))

    monkeypatch.setattr("psycopg_pool.ConnectionPool", FakePool)
    monkeypatch.setattr(core, "_pools", {})

    a = core._pool("postgresql://a")
    assert core._pool("postgresql://a") is a
    assert core._pool("postgresql://b") is not a
    assert [c[0] for c in creados] == ["postgresql://a", "postgresql://b"]
    assert creados[0][1]["configure"] is core._configure_conn


def test_configure_conn_solo_lectura_y_fechas_como_texto():
    conn = _FakeConn()
    core._configure_conn(conn)
    assert conn.read_only is True
    assert conn.loaders == ["timestamptz", "timestamp", "date"]
