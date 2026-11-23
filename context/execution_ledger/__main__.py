"""CLI de operación para personas (decisión D3 de la Fase 3).

Se usa con `docker exec context-mcp /app/.venv/bin/python -m execution_ledger <cmd>`,
normalmente desde `.\\ai-context.ps1 ledger`. Salida en JSON por stdout.

  list [--state S] [--scope X] [--limit N] [--all]
        por defecto, solo las que necesitan atención (unknown y failed non_idempotent)
  show <operation_id>
  resolve <operation_id> --as succeeded|failed|abandoned --note "<texto>"
        resolución humana (actor=human); `abandoned` permite un nuevo intento
  attention
        número de operaciones que necesitan atención (para `doctor`)

La resolución queda registrada como `human`, pero no es infalsificable: quien tenga
acceso a Docker puede ejecutarla. La aprobación firmada llega en la Fase 4.
"""
from __future__ import annotations

import argparse
import json
import sys

from .ledger import STATES, Ledger, LedgerError


def main(argv: list[str]) -> int:
    p = argparse.ArgumentParser(prog="python -m execution_ledger")
    sub = p.add_subparsers(dest="cmd", required=True)
    sp = sub.add_parser("list")
    sp.add_argument("--state", choices=STATES)
    sp.add_argument("--scope")
    sp.add_argument("--limit", type=int, default=50)
    sp.add_argument("--all", action="store_true")
    sp = sub.add_parser("show")
    sp.add_argument("operation_id")
    sp = sub.add_parser("resolve")
    sp.add_argument("operation_id")
    sp.add_argument("--as", dest="outcome", required=True, choices=("succeeded", "failed", "abandoned"))
    sp.add_argument("--note", required=True)
    sub.add_parser("attention")
    a = p.parse_args(argv)

    ledger = Ledger()
    try:
        if a.cmd == "list":
            attention = not (a.all or a.state)
            out = ledger.history(a.scope, state=a.state, limit=a.limit, attention=attention)
        elif a.cmd == "show":
            out = ledger.get(None, operation_id=a.operation_id)
            if out is None:
                raise LedgerError("not_found", "La operación no existe.")
        elif a.cmd == "resolve":
            out = ledger.resolve(a.operation_id, a.outcome, a.note, actor="human")
        else:
            out = {"attention": ledger.attention_count()}
    except LedgerError as exc:
        print(json.dumps({"status": "error", "code": exc.code, "message": exc.message}, ensure_ascii=True))
        return 1
    except Exception as exc:  # noqa: BLE001
        print(json.dumps({"status": "error", "code": "internal", "message": f"{type(exc).__name__}: {exc}"},
                         ensure_ascii=True))
        return 1
    print(json.dumps(out, ensure_ascii=True))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
