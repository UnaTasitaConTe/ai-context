"""Base del Memory Engine: transacciones, auditoría encadenada y verificación de firmas.

La fuente de verdad de una aprobación es su firma: cada lectura revalida firma, hash del
contenido y que no exista una revocación válida (`effective`). Las verificaciones se
cachean por (decisión, fila, firma, payload, hash) porque ECDSA es caro.
"""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Callable

from shared import db

from . import signing
from .contract import (CLOCK_SKEW_MS, GENESIS, MAX_VALIDITY_MS, NONCE_RE, PUBKEY_PATH, MemoryEngineError,
                       content_canonical, row_dict)


class EngineBase:
    def __init__(self, path=None, clock: Callable[[], int] | None = None, pubkey_path=None):
        self.path = path
        self.clock = clock or (lambda: int(time.time() * 1000))
        self.pubkey_path = Path(pubkey_path) if pubkey_path else PUBKEY_PATH
        self._cache: dict[tuple, bool] = {}
        self._cache_lock = threading.Lock()

    # ------------------------------------------------------------------ #
    # Transacciones y auditoría
    # ------------------------------------------------------------------ #
    def _write(self, fn):
        conn = db.connect(self.path)
        try:
            with db.write_tx(conn):
                return fn(conn, self.clock())
        finally:
            conn.close()

    def _read(self, fn):
        conn = db.connect(self.path)
        try:
            with db.read_tx(conn):
                return fn(conn, self.clock())
        finally:
            conn.close()

    @staticmethod
    def _audit(conn, now: int, actor: str, action: str, entry: dict) -> str:
        prev = conn.execute("SELECT hash FROM audit ORDER BY id DESC LIMIT 1").fetchone()
        prev_hash = prev[0] if prev else GENESIS
        text = signing.canonical({"at": now, "actor": actor, "action": action, **entry})
        h = signing.sha256_hex(prev_hash + text)
        conn.execute("INSERT INTO audit (at, actor, action, entry, prev_hash, hash) VALUES (?, ?, ?, ?, ?, ?)",
                     (now, actor, action, text, prev_hash, h))
        return h

    # ------------------------------------------------------------------ #
    # Lectura de versiones y claves
    # ------------------------------------------------------------------ #
    @staticmethod
    def _keys(conn) -> dict[str, dict]:
        cur = conn.execute("SELECT key_id, public_key, active FROM trusted_key")
        return {r[0]: {**json.loads(r[1]), "active": bool(r[2])} for r in cur.fetchall()}

    @staticmethod
    def _version(conn, memory_id: str, version: int) -> dict | None:
        cur = conn.execute("SELECT v.*, m.scope FROM memory_version v JOIN memory m ON m.id = v.memory_id "
                           "WHERE v.memory_id = ? AND v.version = ?", (memory_id, version))
        row = cur.fetchone()
        return row_dict(cur, row) if row else None

    @staticmethod
    def _recomputed_hash(v: dict) -> str:
        return signing.sha256_hex(content_canonical(v["scope"], v["kind"], v["title"], v["body"],
                                                    json.loads(v["tags"]), json.loads(v["evidence"])))

    @staticmethod
    def _public(v: dict) -> dict:
        return {"memory_id": v["memory_id"], "version": v["version"], "scope": v["scope"], "kind": v["kind"],
                "title": v["title"], "body": v["body"], "tags": json.loads(v["tags"]),
                "evidence": json.loads(v["evidence"])}

    # ------------------------------------------------------------------ #
    # Verificación de firmas
    # ------------------------------------------------------------------ #
    def _valid_signed(self, keys: dict, v: dict, row: dict, decision: str) -> bool:
        """Firma válida de una clave de confianza, para `decision`, sobre exactamente este contenido."""
        computed = self._recomputed_hash(v)
        cache_key = (decision, row["id"], row["signature"], row["payload"], v["content_hash"], computed)
        with self._cache_lock:
            if cache_key in self._cache:
                return self._cache[cache_key]
        ok = False
        key = keys.get(row["key_id"])
        if key and computed == v["content_hash"]:
            try:
                p = json.loads(row["payload"])
                ok = (p.get("v") == 1 and p.get("decision") == decision
                      and p.get("memory_id") == v["memory_id"] and p.get("version") == v["version"]
                      and p.get("content_hash") == computed and p.get("key_id") == row["key_id"]
                      and signing.verify(key["x"], key["y"], row["payload"].encode("utf-8"), row["signature"]))
            except (ValueError, TypeError, AttributeError):
                ok = False
        with self._cache_lock:
            self._cache[cache_key] = ok
        return ok

    def _revoked(self, conn, keys: dict, v: dict) -> bool:
        """¿Tiene esta versión una revocación con firma válida?"""
        cur = conn.execute("SELECT * FROM revocation WHERE memory_id = ? AND version = ?",
                           (v["memory_id"], v["version"]))
        return any(self._valid_signed(keys, v, row_dict(cur, r), "revoked") for r in cur.fetchall())

    def _effective(self, conn, keys: dict, memory_id: str) -> dict | None:
        """Versión aprobada vigente: la de la aprobación más alta, si su firma es válida y no
        tiene una revocación válida. Falla cerrado: si la más alta no es válida o está revocada,
        no se recurre a una versión anterior (ya reemplazada por una persona)."""
        cur = conn.execute("SELECT * FROM approval WHERE memory_id = ? AND decision = 'approved' "
                           "ORDER BY version DESC, id DESC LIMIT 1", (memory_id,))
        row = cur.fetchone()
        if not row:
            return None
        a = row_dict(cur, row)
        v = self._version(conn, memory_id, a["version"])
        if v and self._valid_signed(keys, v, a, "approved") and not self._revoked(conn, keys, v):
            return {**v, "approved_at": a["received_at"], "approved_key_id": a["key_id"]}
        return None

    def _check_signed(self, conn, now: int, payload: bytes, signature_hex: str, purpose: str) -> dict:
        """Verifica una decisión firmada que llega (formato, clave activa, firma, vigencia y
        nonce de un solo uso) y consume el nonce."""
        try:
            p = json.loads(payload.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise MemoryEngineError("invalid_payload", f"Payload no es JSON UTF-8: {exc}") from exc
        if not isinstance(p, dict) or p.get("v") != 1:
            raise MemoryEngineError("invalid_payload", "Payload sin versión 1.")
        nonce = p.get("nonce")
        if not isinstance(nonce, str) or not NONCE_RE.match(nonce):
            raise MemoryEngineError("invalid_payload", "Nonce inválido.")
        issued, expires = p.get("issued_at"), p.get("expires_at")
        if not (isinstance(issued, int) and isinstance(expires, int)) or expires <= issued \
                or expires - issued > MAX_VALIDITY_MS:
            raise MemoryEngineError("invalid_payload", "issued_at/expires_at inválidos (validez máxima 1 h).")
        active = conn.execute("SELECT key_id, public_key FROM trusted_key WHERE active = 1").fetchone()
        if not active:
            raise MemoryEngineError("no_key", "No hay clave de aprobación fijada (memory-keygen.ps1).")
        if p.get("key_id") != active[0]:
            raise MemoryEngineError("wrong_key", "La firma no corresponde a la clave de aprobación activa.")
        k = json.loads(active[1])
        if not signing.verify(k["x"], k["y"], payload, signature_hex):
            raise MemoryEngineError("invalid_signature", "Firma inválida.")
        if now > expires or issued > now + CLOCK_SKEW_MS:
            raise MemoryEngineError("expired", "La aprobación caducó o tiene fecha futura; firme de nuevo.")
        if conn.execute("SELECT 1 FROM used_nonce WHERE nonce = ?", (nonce,)).fetchone():
            raise MemoryEngineError("replayed", "Este nonce ya se usó.")
        conn.execute("INSERT INTO used_nonce (nonce, purpose, at) VALUES (?, ?, ?)", (nonce, purpose, now))
        return p
