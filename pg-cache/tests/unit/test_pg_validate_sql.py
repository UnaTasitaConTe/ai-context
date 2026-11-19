import pytest

from pg_cache_mcp import core
from pg_cache_mcp.core import QueryRejected, validate_sql


@pytest.mark.parametrize("sql", [
    "SELECT 1",
    "select a from t where b = %s",
    "WITH x AS (SELECT 1 AS n) SELECT n FROM x",
    "SELECT 'delete; --' AS texto",
    'SELECT "update" FROM t',
])
def test_acepta_lectura(sql):
    assert validate_sql(sql)


def test_quita_punto_y_coma_final():
    assert validate_sql("SELECT 1;") == "SELECT 1"


@pytest.mark.parametrize("sql", [
    "",
    "   ",
    "DELETE FROM t",
    "UPDATE t SET a = 1",
    "INSERT INTO t VALUES (1)",
    "DROP TABLE t",
    "SELECT 1; SELECT 2",
    "SELECT * FROM t -- comentario",
    "SELECT /* c */ 1",
    "SELECT * INTO x FROM t",
    "SELECT * FROM t FOR UPDATE",
    "SELECT pg_sleep(1)",
    "SELECT * FROM pg_authid",
    "SELECT E'a'",
    "EXPLAIN SELECT 1",
    "SELECT " + "a" * 6000,
])
def test_rechaza_no_lectura(sql):
    with pytest.raises(QueryRejected):
        validate_sql(sql)


def test_cache_key_es_estable_ante_espacios_y_sensible_a_params():
    a = core.cache_key("fvp", "SELECT   1", [1])
    b = core.cache_key("fvp", "SELECT 1", [1])
    c = core.cache_key("fvp", "SELECT 1", [2])
    assert a == b
    assert a != c
    assert a.startswith("pgmcp:v1:sql:fvp:")
