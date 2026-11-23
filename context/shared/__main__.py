"""CLI interna para `docker exec context-mcp /app/.venv/bin/python -m shared <cmd>`.

  check            estado de la base (solo lectura; no la crea). Código 1 si algo falla.
  backup <destino> copia coherente en caliente con SHA-256.
  migrate          aplica las migraciones pendientes.

Salida en JSON por stdout.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

from . import config, db


def _check() -> tuple[dict, bool]:
    path = config.DB_PATH
    out = {"path": path, "exists": bool(path) and Path(path).is_file()}
    if not out["exists"]:
        return out, False
    conn = db.connect(path, create=False)
    try:
        out["journal_mode"] = conn.execute("PRAGMA journal_mode").fetchone()[0]
        out["integrity"] = db.integrity(conn)[:5]
        out["migrations"] = db.migration_status(conn)
        out["bytes"] = Path(path).stat().st_size
    finally:
        conn.close()
    m = out["migrations"]
    ok = (out["journal_mode"] == "wal" and out["integrity"] == ["ok"]
          and not (m["pending"] or m["mismatched"] or m["unknown"]))
    return out, ok


def main(argv: list[str]) -> int:
    if not argv or argv[0] not in ("check", "backup", "migrate"):
        print(__doc__, file=sys.stderr)
        return 2
    cmd = argv[0]
    try:
        if cmd == "check":
            out, ok = _check()
            out["ok"] = ok
        elif cmd == "backup":
            if len(argv) != 2:
                print("Uso: python -m shared backup <destino>", file=sys.stderr)
                return 2
            out, ok = db.backup_to(argv[1]), True
        else:
            conn = db.connect()
            try:
                out = {"applied": db.migrate(conn), "schema_version": db.schema_version(conn)}
            finally:
                conn.close()
            ok = True
    except Exception as exc:  # noqa: BLE001 - se informa como JSON y código 1
        out, ok = {"error": f"{type(exc).__name__}: {exc}"}, False
    print(json.dumps(out, ensure_ascii=False))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
