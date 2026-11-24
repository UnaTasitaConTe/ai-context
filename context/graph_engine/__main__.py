"""CLI del Graph Engine para `docker exec context-mcp /app/.venv/bin/python -m graph_engine`.

  stats   grafos construidos: proyecto, nodos, aristas y última consulta (para doctor)
  prune   borra ahora los grafos de proyectos deshabilitados, fuera del registro o sin uso

Salida JSON en ASCII (PowerShell 5.1 decodifica mal UTF-8 desde docker exec).
"""
from __future__ import annotations

import json
import os
import sys

from .engine import GraphEngine


def _engine() -> GraphEngine:
    # Composición: fuente y proyección reales viven en repo_context (Valkey).
    from repo_context.graph_source import ValkeyGraphProjection, ValkeyGraphSource
    return GraphEngine(source=ValkeyGraphSource(), projection=ValkeyGraphProjection())


def main(argv: list[str]) -> int:
    cmd = argv[0] if argv else ""
    try:
        eng = _engine()
        if cmd == "stats":
            out = [{k: b[k] for k in ("project", "index_version", "files", "nodes", "edges", "built_at",
                                      "last_used_at")} for b in eng.stats()]
        elif cmd == "prune":
            from repo_context import registry
            keep = {p["id"] for p in registry.list_projects() if p.get("enabled", True)}
            out = {"removed": eng.prune(keep, int(os.getenv("REPO_CONTEXT_GRAPH_MAX_AGE_DAYS", "30")))}
        else:
            print(__doc__, file=sys.stderr)
            return 2
    except Exception as exc:  # noqa: BLE001
        print(json.dumps({"status": "error", "message": f"{type(exc).__name__}: {exc}"}, ensure_ascii=True))
        return 1
    print(json.dumps(out, ensure_ascii=True))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
