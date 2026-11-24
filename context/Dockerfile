# Servicio MCP permanente de repo-context (streamable-http).
# Solo contiene las dependencias de este stack: no incluye psycopg ni fastembed.
# Fase 10: multietapa; uv (unos 57 MB) solo esta en la etapa de construccion.
FROM python:3.12-slim AS build

# uv fijado para que el build sea reproducible.
COPY --from=ghcr.io/astral-sh/uv:0.11.0 /uv /uvx /bin/

WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_NO_CACHE=1

# Dependencias primero (capa cacheable).
COPY pyproject.toml uv.lock ./
COPY repo_context ./repo_context
COPY shared ./shared
COPY execution_ledger ./execution_ledger
COPY memory_engine ./memory_engine
COPY invalidation_engine ./invalidation_engine
COPY graph_engine ./graph_engine
COPY migrations ./migrations
RUN uv sync --frozen --no-dev

FROM python:3.12-slim

WORKDIR /app
COPY --from=build /app /app

# Usuario sin privilegios; /app solo se lee (rootfs read_only), no hace falta chown.
RUN useradd --system --uid 10001 --no-create-home --shell /usr/sbin/nologin app

# Punto de montaje del volumen SQLite (Fase 2). Un volumen nombrado vacio hereda
# este propietario y modo al montarse por primera vez.
RUN mkdir -p /var/lib/ai-context && chown app:app /var/lib/ai-context && chmod 0750 /var/lib/ai-context

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    REPO_CONTEXT_TRANSPORT=streamable-http \
    REPO_CONTEXT_HTTP_HOST=0.0.0.0 \
    REPO_CONTEXT_HTTP_PORT=8848

USER app
EXPOSE 8848

# Se usa el interprete del venv directamente (sin `uv run`), de modo que el
# contenedor puede ejecutarse con sistema de archivos de solo lectura.
CMD ["/app/.venv/bin/python", "-m", "repo_context.mcp_server"]
