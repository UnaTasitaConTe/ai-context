"""CLI del Invalidation Engine para `docker exec context-mcp /app/.venv/bin/python -m invalidation_engine`.

  stale              memorias aprobadas vigentes cuya evidencia cambió (evaluación en vivo contra el índice)
  sweep              ejecuta un barrido ahora (lo hace el servicio cada 30 s)
  events [--subject S] [--limit N]   historial de cambios de frescura

Salida JSON en ASCII (PowerShell 5.1 decodifica mal UTF-8 desde docker exec).
"""
from __future__ import annotations

import argparse
import json
import sys

from shared import db

from .engine import InvalidationEngine, memory_subject


def _engine() -> InvalidationEngine:
    # Composición: el lector real del índice vive en repo_context (Valkey).
    from repo_context.index_reader import ValkeyIndexReader
    return InvalidationEngine(reader=ValkeyIndexReader())


def _stale(eng: InvalidationEngine) -> list[dict]:
    conn = db.connect()
    try:
        rows = conn.execute(
            "SELECT m.id, m.current_version, m.scope, v.title FROM memory m "
            "JOIN memory_version v ON v.memory_id = m.id AND v.version = m.current_version "
            "WHERE m.current_version IS NOT NULL").fetchall()
    finally:
        conn.close()
    states = eng.evaluate([memory_subject(r[0], r[1]) for r in rows])
    out = []
    for mid, version, scope, title in rows:
        s = states[memory_subject(mid, version)]
        if s["state"] == "stale":
            out.append({"memory_id": mid, "version": version, "scope": scope, "title": title,
                        "reasons": s["reasons"]})
    return out


def main(argv: list[str]) -> int:
    p = argparse.ArgumentParser(prog="python -m invalidation_engine")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("stale")
    sub.add_parser("sweep")
    sp = sub.add_parser("events")
    sp.add_argument("--subject")
    sp.add_argument("--limit", type=int, default=50)
    a = p.parse_args(argv)
    try:
        eng = _engine()
        if a.cmd == "stale":
            out = _stale(eng)
        elif a.cmd == "sweep":
            out = eng.sweep()
        else:
            out = eng.events(a.subject, a.limit)
    except Exception as exc:  # noqa: BLE001
        print(json.dumps({"status": "error", "code": "internal", "message": f"{type(exc).__name__}: {exc}"},
                         ensure_ascii=True))
        return 1
    print(json.dumps(out, ensure_ascii=True))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
