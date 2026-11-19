# MCP postgres-cache permanente (streamable-http) con embeddings locales.
# El modelo ONNX se hornea en la imagen: el contenedor corre con FS de solo
# lectura y sin acceso a Hugging Face en tiempo de ejecucion.
FROM python:3.12-slim

# uv fijado para que el build sea reproducible.
COPY --from=ghcr.io/astral-sh/uv:0.11.0 /uv /uvx /bin/

WORKDIR /app

# Dependencias primero (capa cacheable).
COPY pyproject.toml uv.lock ./
COPY pg_cache_mcp ./pg_cache_mcp
RUN uv sync --frozen --no-dev --extra postgres --extra semantic

# Usuario sin privilegios; /app solo se lee (rootfs read_only), no hace falta chown.
RUN useradd --system --uid 10001 --no-create-home --shell /usr/sbin/nologin app

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PG_MCP_EMBED_CACHE=/app/models

RUN /app/.venv/bin/python -c "from pg_cache_mcp import config; from fastembed import TextEmbedding; list(TextEmbedding(config.EMBED_MODEL, cache_dir=config.EMBED_CACHE).embed(['ok']))" \
    && chmod -R a+rX /app/models

ENV HF_HUB_OFFLINE=1 \
    HF_HUB_DISABLE_TELEMETRY=1 \
    PG_MCP_TRANSPORT=streamable-http \
    PG_MCP_HTTP_HOST=0.0.0.0 \
    PG_MCP_HTTP_PORT=8849

USER app
EXPOSE 8849

CMD ["/app/.venv/bin/python", "-m", "pg_cache_mcp.server"]
