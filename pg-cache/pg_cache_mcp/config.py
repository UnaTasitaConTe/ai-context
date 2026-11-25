"""Configuración del MCP PostgreSQL + caché Valkey (todo sobrescribible por entorno)."""
from __future__ import annotations

import os
import re
from pathlib import Path

from dotenv import dotenv_values, load_dotenv

_ROOT = Path(__file__).resolve().parents[1]
# .env (general) y pg-mcp.env (solo conexiones PG_MCP_DSN_*; es lo único que se monta en Docker).
ENV_FILES = [_ROOT / ".env", _ROOT / "pg-mcp.env"]
for _f in ENV_FILES:
    load_dotenv(_f)

SERVER_NAME = os.getenv("PG_MCP_SERVER_NAME", "postgres-cache")

_DSN_PREFIX = "PG_MCP_DSN_"


def databases() -> dict[str, str]:
    """Conexiones nombradas, leídas del entorno en cada llamada.

    Una por base: PG_MCP_DSN_<ALIAS>=postgresql://... (alias en minúsculas).
    Agregar o quitar una base = agregar o quitar una línea en .env; el código y
    mcp.json no cambian. PG_MCP_DSN (sin sufijo) se expone como alias 'default'.
    Usar roles de SOLO LECTURA (GRANT SELECT).
    """
    # Se relee .env en cada llamada: el servicio permanente (en caliente) toma
    # bases nuevas sin reiniciarse. Lo que esté en el entorno tiene prioridad.
    merged = {}
    for f in ENV_FILES:
        merged.update(dotenv_values(f))
    merged.update(os.environ)
    out = {k[len(_DSN_PREFIX):].lower(): v for k, v in merged.items()
           if k.startswith(_DSN_PREFIX) and v and v.strip()}
    if merged.get("PG_MCP_DSN"):
        out.setdefault("default", merged["PG_MCP_DSN"])
    # En Docker, 127.0.0.1/localhost del DSN apuntan al contenedor: se reemplazan
    # por el host (p. ej. host.docker.internal) para reutilizar el MISMO DSN.
    target = os.getenv("PG_MCP_REWRITE_LOOPBACK_TO")
    if target:
        out = {k: re.sub(r"@(127\.0\.0\.1|localhost)(?=[:/?]|$)", "@" + target, v)
               for k, v in out.items()}
    return out

# Valkey: URL propia del MCP; si no existe se usa la del resto de la herramienta.
VALKEY_URL = os.getenv("PG_MCP_VALKEY_URL") or os.getenv("VALKEY_URL")

# Prefijo de claves. Debe coincidir con el patrón ~pgmcp:v1:* del ACL (valkey-acl.ps1).
KEY_PREFIX = os.getenv("PG_MCP_PREFIX", "pgmcp:v1")

DEFAULT_TTL = int(os.getenv("PG_MCP_DEFAULT_TTL", "3600"))     # 1 h
MAX_TTL = int(os.getenv("PG_MCP_MAX_TTL", "86400"))            # 24 h
MAX_ROWS = int(os.getenv("PG_MCP_MAX_ROWS", "500"))
STATEMENT_TIMEOUT_MS = int(os.getenv("PG_MCP_STATEMENT_TIMEOUT_MS", "15000"))
POOL_MIN_SIZE = int(os.getenv("PG_MCP_POOL_MIN_SIZE", "1"))
POOL_MAX_SIZE = int(os.getenv("PG_MCP_POOL_MAX_SIZE", "3"))
POOL_MAX_IDLE_S = int(os.getenv("PG_MCP_POOL_MAX_IDLE_S", "600"))
POOL_MAX_LIFETIME_S = int(os.getenv("PG_MCP_POOL_MAX_LIFETIME_S", "1800"))
MAX_CACHE_BYTES = int(os.getenv("PG_MCP_MAX_CACHE_BYTES", str(1_000_000)))
MAX_SQL_CHARS = int(os.getenv("PG_MCP_MAX_SQL_CHARS", "5000"))

# --- Servicio permanente (transport streamable-http) -------------------------
# 'stdio' (por defecto) o 'streamable-http' (servicio caliente). En Docker
# (servicio pg-mcp) los túneles del host se alcanzan por host.docker.internal.
TRANSPORT = os.getenv("PG_MCP_TRANSPORT", "stdio")
HTTP_HOST = os.getenv("PG_MCP_HTTP_HOST", "127.0.0.1")
HTTP_PORT = int(os.getenv("PG_MCP_HTTP_PORT", "8849"))
HTTP_PATH = os.getenv("PG_MCP_HTTP_PATH", "/mcp")
HTTP_URL = os.getenv("PG_MCP_HTTP_URL", f"http://127.0.0.1:{HTTP_PORT}{HTTP_PATH}")
AUTH_TOKEN = os.getenv("PG_MCP_AUTH_TOKEN") or None

# --- Índice semántico del esquema (valkey-search + embeddings locales) -------
# Modelo local (fastembed/ONNX): ningún dato sale de la máquina.
EMBED_MODEL = os.getenv("PG_MCP_EMBED_MODEL",
                        "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2")
EMBED_DIM = int(os.getenv("PG_MCP_EMBED_DIM", "384"))
# Caché del modelo: en Docker se hornea en la imagen (/app/models).
EMBED_CACHE = os.getenv("PG_MCP_EMBED_CACHE", str(_ROOT / ".cache" / "fastembed"))
# Columnas por fragmento: tablas anchas se parten en varios vectores.
EMBED_COLUMNS_PER_CHUNK = int(os.getenv("PG_MCP_EMBED_COLUMNS_PER_CHUNK", "25"))
# Precarga el modelo al arrancar el servicio permanente (evita el cold-start).
EMBED_WARM_ON_START = os.getenv("PG_MCP_EMBED_WARM_ON_START", "true").lower() in ("1", "true", "yes")
# Fase 10: hilos de ONNX (por defecto usaba todos los núcleos: 40 hilos para un modelo
# pequeño) y descarga del modelo tras N minutos sin uso (~570 MB; recargarlo tarda ~3 s).
# 0 = no descargar nunca.
EMBED_THREADS = int(os.getenv("PG_MCP_EMBED_THREADS", "2"))
EMBED_IDLE_MINUTES = int(os.getenv("PG_MCP_EMBED_IDLE_MINUTES", "30"))
