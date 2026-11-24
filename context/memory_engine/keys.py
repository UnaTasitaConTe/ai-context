"""Gestión de la clave de aprobación: fijar, rotar (firmado por la activa), reinicializar y estado."""
from __future__ import annotations

import json

from shared.redaction import redact

from . import signing
from .base import EngineBase
from .contract import MemoryEngineError, row_dict


class KeyManagement(EngineBase):
    def _file_key(self) -> dict | None:
        try:
            d = json.loads(self.pubkey_path.read_text(encoding="utf-8-sig"))
            signing.public_key(d["x"], d["y"])
            return {"x": d["x"], "y": d["y"], "key_id": signing.key_id(d["x"], d["y"])}
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def pin_key(self) -> dict:
        """Fija la clave pública montada si no hay ninguna activa (primer uso o tras reinicializar)."""
        fk = self._file_key()
        if not fk:
            raise MemoryEngineError("no_key_file", f"No hay una clave pública válida en {self.pubkey_path}.")

        def fn(conn, now):
            active = conn.execute("SELECT key_id FROM trusted_key WHERE active = 1").fetchone()
            if active:
                if active[0] == fk["key_id"]:
                    return {"status": "already_pinned", "key_id": fk["key_id"]}
                raise MemoryEngineError("key_mismatch",
                                        "Ya hay otra clave fijada; use la rotación firmada o reinicialice.")
            known = conn.execute("SELECT 1 FROM trusted_key WHERE key_id = ?", (fk["key_id"],)).fetchone()
            if known:
                conn.execute("UPDATE trusted_key SET active = 1 WHERE key_id = ?", (fk["key_id"],))
            else:
                conn.execute("INSERT INTO trusted_key (key_id, public_key, pinned_at, active) VALUES (?, ?, ?, 1)",
                             (fk["key_id"], signing.canonical({"x": fk["x"], "y": fk["y"]}), now))
            self._audit(conn, now, "operator", "pin_key", {"key_id": fk["key_id"]})
            return {"status": "pinned", "key_id": fk["key_id"]}

        return self._write(fn)

    def rotate_key(self, payload: bytes, signature_hex: str) -> dict:
        """Clave nueva firmada por la activa."""
        def fn(conn, now):
            p = self._check_signed(conn, now, payload, signature_hex, "rotate_key")
            nk = p.get("new_key") or {}
            if p.get("action") != "rotate_key" or not isinstance(nk, dict):
                raise MemoryEngineError("invalid_payload", "Payload de rotación inválido.")
            try:
                signing.public_key(nk.get("x"), nk.get("y"))
            except (ValueError, TypeError) as exc:
                raise MemoryEngineError("invalid_payload", f"Clave nueva inválida: {exc}") from exc
            new_id = signing.key_id(nk["x"], nk["y"])
            if conn.execute("SELECT 1 FROM trusted_key WHERE key_id = ?", (new_id,)).fetchone():
                raise MemoryEngineError("invalid_payload", "La clave nueva ya es conocida.")
            conn.execute("UPDATE trusted_key SET active = 0 WHERE key_id = ?", (p["key_id"],))
            conn.execute("INSERT INTO trusted_key (key_id, public_key, pinned_at, rotated_from, active) "
                         "VALUES (?, ?, ?, ?, 1)",
                         (new_id, signing.canonical({"x": nk["x"], "y": nk["y"]}), now, p["key_id"]))
            self._audit(conn, now, "human", "rotate_key", {"from": p["key_id"], "to": new_id, "nonce": p["nonce"]})
            return {"status": "rotated", "from": p["key_id"], "key_id": new_id}

        return self._write(fn)

    def reset_keys(self, note: str) -> dict:
        """Reinicialización manual (clave perdida). Las aprobaciones previas siguen verificándose."""
        if not isinstance(note, str) or not note.strip():
            raise MemoryEngineError("invalid_argument", "Se requiere una nota.")

        def fn(conn, now):
            ids = [r[0] for r in conn.execute("SELECT key_id FROM trusted_key WHERE active = 1")]
            conn.execute("UPDATE trusted_key SET active = 0 WHERE active = 1")
            self._audit(conn, now, "operator", "reset_keys", {"deactivated": ids, "note": redact(note.strip())[:500]})
            return {"status": "reset", "deactivated": ids}

        return self._write(fn)

    def key_status(self) -> dict:
        fk = self._file_key()

        def fn(conn, now):
            cur = conn.execute("SELECT key_id, pinned_at, rotated_from, active FROM trusted_key ORDER BY pinned_at")
            keys = [row_dict(cur, r) for r in cur.fetchall()]
            active = next((k for k in keys if k["active"]), None)
            return {"active": active, "keys": keys,
                    "file": {"path": str(self.pubkey_path), "valid": fk is not None,
                             "key_id": fk["key_id"] if fk else None,
                             "matches_active": bool(fk and active and fk["key_id"] == active["key_id"])}}

        return self._read(fn)
