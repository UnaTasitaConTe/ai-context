# Imagen multi-etapa:
#   - repo-context (por defecto): servicio MCP permanente de repo-context.
#   - pg-mcp: MCP postgres-cache con embeddings locales (fastembed) y el modelo
#     horneado en la imagen (sin descargas en tiempo de ejecución).
FROM python:3.12-slim AS base

# uv para instalar el proyecto de forma reproducible.
COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/

WORKDIR /app

# Instalar dependencias primero (capa cacheable).
COPY pyproject.toml uv.lock ./
COPY repo_context ./repo_context
COPY pg_cache_mcp ./pg_cache_mcp
RUN uv sync --frozen --no-dev --extra postgres

# Usuario sin privilegios: el servicio solo lee projects.json y habla con Valkey.
RUN useradd --system --uid 10001 --no-create-home --shell /usr/sbin/nologin app

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

# --------------------------------------------------------------------------- #
FROM base AS pg-mcp

RUN uv sync --frozen --no-dev --extra postgres --extra semantic

# Modelo de embeddings dentro de la imagen: el contenedor corre con FS de solo
# lectura y sin acceso a Hugging Face en tiempo de ejecución.
ENV PG_MCP_EMBED_CACHE=/app/models
RUN /app/.venv/bin/python -c "from pg_cache_mcp import config; from fastembed import TextEmbedding; list(TextEmbedding(config.EMBED_MODEL, cache_dir=config.EMBED_CACHE).embed(['ok']))" \
    && chown -R app:app /app
ENV HF_HUB_OFFLINE=1 \
    HF_HUB_DISABLE_TELEMETRY=1 \
    PG_MCP_TRANSPORT=streamable-http \
    PG_MCP_HTTP_HOST=0.0.0.0 \
    PG_MCP_HTTP_PORT=8849
USER app
EXPOSE 8849
CMD ["/app/.venv/bin/python", "-m", "pg_cache_mcp.server"]

# --------------------------------------------------------------------------- #
FROM base AS repo-context

RUN chown -R app:app /app
USER app

# Transport HTTP escuchando en todas las interfaces del contenedor.
ENV REPO_CONTEXT_TRANSPORT=streamable-http \
    REPO_CONTEXT_HTTP_HOST=0.0.0.0 \
    REPO_CONTEXT_HTTP_PORT=8848

EXPOSE 8848

# Se usa el intérprete del venv directamente (sin `uv run`), de modo que el
# contenedor puede ejecutarse con sistema de archivos de solo lectura.
CMD ["/app/.venv/bin/python", "-m", "repo_context.mcp_server"]
