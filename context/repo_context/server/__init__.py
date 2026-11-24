"""Servicio MCP de repo-context (Fase 10: sale de mcp_server.py).

  app.py           instancia FastMCP (protección DNS rebinding)
  common.py        límites de entrada, validación, resolución del proyecto, métricas
  engines.py       motores perezosos (ledger, memorias, invalidación, grafo)
  search_tools.py  búsqueda, esquema, contexto de archivo, resumen y reindexado
  ledger_tools.py  Execution Ledger (Fase 3)
  graph_tools.py   Graph Engine (Fase 6)
  status_tool.py   estado en una llamada (Fase 9)
  memory_tools.py  Memory Engine (Fase 4) con frescura (Fase 5)
  workers.py       hilos de fondo (leases, frescura, limpieza del grafo, precalentamiento)
  auth.py          middleware Bearer del endpoint HTTP

El orden de importación de los módulos de tools fija el orden de `tools/list`.
"""
