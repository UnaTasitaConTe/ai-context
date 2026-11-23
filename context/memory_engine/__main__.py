"""CLI del Memory Engine para `docker exec context-mcp /app/.venv/bin/python -m memory_engine`.

La usan `ai-context.ps1 memory`, `scripts/memory-approve.ps1` y `scripts/memory-keygen.ps1`.
Salida JSON en ASCII (PowerShell 5.1 decodifica mal UTF-8 desde docker exec).

  pending [--limit N]                         propuestas pendientes de todos los scopes
  show <memory_id> [--version N]              texto canónico exacto que se firma y su hash
  apply-decision --payload-b64 B --signature HEX   aprobación o rechazo firmado
  pin-key                                     fija la clave pública montada si no hay ninguna activa
  rotate-key --payload-b64 B --signature HEX  rota a una clave nueva firmada por la activa
  reset-keys --note TEXTO                     reinicialización manual (clave perdida); queda auditada
  key-status | verify-audit | stats           diagnóstico (doctor)

Ninguna orden permite aprobar sin una firma válida de la clave fijada.
"""
from __future__ import annotations

import argparse
import base64
import binascii
import json
import sys

from .engine import MemoryEngine, MemoryEngineError


def main(argv: list[str]) -> int:
    p = argparse.ArgumentParser(prog="python -m memory_engine")
    sub = p.add_subparsers(dest="cmd", required=True)
    sp = sub.add_parser("pending")
    sp.add_argument("--limit", type=int, default=50)
    sp = sub.add_parser("show")
    sp.add_argument("memory_id")
    sp.add_argument("--version", type=int)
    for name in ("apply-decision", "rotate-key"):
        sp = sub.add_parser(name)
        sp.add_argument("--payload-b64", required=True)
        sp.add_argument("--signature", required=True)
    sub.add_parser("pin-key")
    sp = sub.add_parser("reset-keys")
    sp.add_argument("--note", required=True)
    for name in ("key-status", "verify-audit", "stats"):
        sub.add_parser(name)
    a = p.parse_args(argv)

    eng = MemoryEngine()
    try:
        if a.cmd == "pending":
            out = eng.proposals(None, state="proposed", limit=a.limit)
        elif a.cmd == "show":
            out = eng.show(a.memory_id, a.version)
        elif a.cmd in ("apply-decision", "rotate-key"):
            try:
                payload = base64.b64decode(a.payload_b64, validate=True)
            except (binascii.Error, ValueError) as exc:
                raise MemoryEngineError("invalid_payload", f"payload-b64 inválido: {exc}") from exc
            fn = eng.apply_decision if a.cmd == "apply-decision" else eng.rotate_key
            out = fn(payload, a.signature.strip().lower())
        elif a.cmd == "pin-key":
            out = eng.pin_key()
        elif a.cmd == "reset-keys":
            out = eng.reset_keys(a.note)
        elif a.cmd == "key-status":
            out = eng.key_status()
        elif a.cmd == "verify-audit":
            out = eng.verify_audit()
        else:
            out = eng.stats()
    except MemoryEngineError as exc:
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
