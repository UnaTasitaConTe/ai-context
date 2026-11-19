"""Guardia global de las pruebas del stack pg-cache.

Ninguna prueba puede alcanzar el Valkey real ni PostgreSQL. La URL se fija a un
puerto inalcanzable ANTES de importar pg_cache_mcp: load_dotenv no pisa las
variables que ya estan definidas.
"""
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

BLOCKED_URL = "redis://127.0.0.1:1/0"
os.environ["VALKEY_URL"] = BLOCKED_URL
os.environ["PG_MCP_VALKEY_URL"] = BLOCKED_URL


@pytest.fixture(autouse=True)
def valkey_bloqueado():
    from pg_cache_mcp import config

    assert config.VALKEY_URL == BLOCKED_URL
    yield
