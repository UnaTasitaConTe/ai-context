"""Punto de entrada del servicio MCP de repo-context.

Las tools viven en `repo_context/server/` (Fase 10); este módulo las registra (en el orden
de `tools/list`), las reexporta para el shim y los hooks (p. ej. `reindex_tool`, que se
ejecuta en el host) y arranca el transport elegido por REPO_CONTEXT_TRANSPORT.
"""
import logging
import sys

from . import config
from .server.app import mcp
from .server.search_tools import (get_file_context_tool, get_outline_tool, get_repo_overview,  # noqa: F401
                                  reindex_tool, search_context_tool)
from .server.ledger_tools import (ledger_complete_tool, ledger_get_tool, ledger_heartbeat_tool,  # noqa: F401
                                  ledger_history_tool, ledger_reserve_tool, ledger_resolve_tool,
                                  ledger_start_tool)
from .server.graph_tools import graph_impact_tool, graph_neighbors_tool, graph_status_tool  # noqa: F401
from .server.status_tool import ai_context_status_tool  # noqa: F401
from .server.memory_tools import (memory_get_tool, memory_proposals_tool, memory_propose_tool,  # noqa: F401
                                  memory_search_tool)

log = logging.getLogger("repo_context.server")


def main():
    """Punto de entrada. El transport se elige por REPO_CONTEXT_TRANSPORT
    ('stdio' por defecto, o 'streamable-http' para el servicio permanente)."""
    logging.basicConfig(level=logging.INFO, stream=sys.stderr,
                        format="%(asctime)s %(levelname)s %(name)s %(message)s")
    if config.TRANSPORT != "streamable-http":
        mcp.run(transport=config.TRANSPORT)
        return

    if not config.AUTH_TOKEN or len(config.AUTH_TOKEN) < 24:
        sys.exit("REPO_CONTEXT_AUTH_TOKEN es obligatorio (mínimo 24 caracteres) "
                 "en modo streamable-http. Defínalo en .env.")

    from .server import workers
    from .server.auth import BearerAuthMiddleware

    # Persistencia SQLite (Fase 2): solo si el despliegue define la ruta. Si la base
    # o las migraciones fallan, el servicio no arranca.
    from shared import config as shared_config
    if shared_config.DB_PATH:
        from shared import db
        try:
            state = db.init()
        except Exception as exc:  # noqa: BLE001
            sys.exit(f"SQLite no disponible en {shared_config.DB_PATH}: {exc}")
        log.info("SQLite listo: %s, esquema %s, migraciones aplicadas %s",
                 shared_config.DB_PATH, state["schema_version"], state["applied"])
        workers.start(workers.ledger_sweeper, "ledger-sweeper")
        workers.start(workers.invalidation_sweeper, "invalidation-sweeper")
        workers.start(workers.graph_pruner, "graph-pruner")

    import uvicorn
    app = BearerAuthMiddleware(mcp.streamable_http_app(), config.AUTH_TOKEN)
    if config.WARM_ON_START:
        workers.start(workers.warm_worker, "warm-worker")
    uvicorn.run(app, host=config.HTTP_HOST, port=config.HTTP_PORT, log_level="info")


if __name__ == "__main__":
    main()
