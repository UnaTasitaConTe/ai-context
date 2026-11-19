"""Métricas ligeras en proceso para el servidor MCP.

Registra, por herramienta: número de llamadas, errores, latencia (p50/p95/max)
y tamaño de respuesta (caracteres y tokens aproximados). Cada llamada además se
emite como una línea JSON por el logger `repo_context.metrics` (visible con
`docker compose logs mcp`). No persiste nada ni depende de servicios externos.
"""
from __future__ import annotations

import json
import logging
import threading
import time
from collections import deque

log = logging.getLogger("repo_context.metrics")
_WINDOW = 500
_lock = threading.Lock()
_started = time.time()
_tools: dict[str, dict] = {}


def record(tool: str, ms: float, chars: int, ok: bool, project: str | None = None) -> None:
    with _lock:
        t = _tools.setdefault(tool, {
            "calls": 0, "errors": 0, "chars": 0,
            "lat": deque(maxlen=_WINDOW), "max_ms": 0.0,
        })
        t["calls"] += 1
        t["errors"] += 0 if ok else 1
        t["chars"] += chars
        t["lat"].append(ms)
        t["max_ms"] = max(t["max_ms"], ms)
    log.info(json.dumps({
        "event": "tool_call", "tool": tool, "project": project,
        "ms": round(ms, 1), "chars": chars, "approx_tokens": chars // 4, "ok": ok,
    }))


def _pct(sorted_vals, p):
    if not sorted_vals:
        return 0.0
    idx = min(len(sorted_vals) - 1, int(round(p * (len(sorted_vals) - 1))))
    return round(sorted_vals[idx], 1)


def snapshot() -> dict:
    with _lock:
        out = {}
        for name, t in _tools.items():
            lat = sorted(t["lat"])
            out[name] = {
                "calls": t["calls"], "errors": t["errors"],
                "p50_ms": _pct(lat, 0.5), "p95_ms": _pct(lat, 0.95),
                "max_ms": round(t["max_ms"], 1),
                "avg_response_tokens": (t["chars"] // 4 // t["calls"]) if t["calls"] else 0,
            }
        return {"uptime_s": int(time.time() - _started), "tools": out}
