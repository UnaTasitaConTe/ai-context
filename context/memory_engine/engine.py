"""Memory Engine: propuestas, aprobación firmada, versiones, búsqueda FTS5 y auditoría.

Reglas en docs/fase4-plan.md. La fuente de verdad de una aprobación es su firma (ver
`base.py`). Los campos `state` y `current_version` son índices de trabajo; si alguien los
altera en la base sin firma válida, la memoria no se devuelve. No depende de MCP.

Módulos: `contract` (límites y validación), `base` (transacciones, auditoría y firmas),
`keys` (clave de aprobación) y este (operaciones de cliente y de persona).
"""
from __future__ import annotations

import json
import uuid

from shared.redaction import redact

from . import signing
from .contract import (GENESIS, KINDS, MAX_BODY, MAX_PAGE, MAX_TITLE, MemoryEngineError, clean_evidence,
                       clean_tags, clean_text, content_canonical, fts_query, row_dict)
from .keys import KeyManagement


class MemoryEngine(KeyManagement):
    # ------------------------------------------------------------------ #
    # Cliente (tools MCP)
    # ------------------------------------------------------------------ #
    def propose(self, scope: str, kind: str, title: str, body: str, tags=None, evidence=None,
                memory_id: str | None = None, proposed_by: str | None = None,
                allowed_scopes: tuple[str, ...] | None = None, binder=None) -> dict:
        """`binder` (Fase 5): liga cada evidencia al sha256 del índice (añade `project` y
        `sha256`, que quedan dentro del contenido firmado) y guarda las ligaduras."""
        if kind not in KINDS:
            raise MemoryEngineError("invalid_argument", f"'kind' debe ser uno de {', '.join(KINDS)}.")
        title = clean_text("title", title, MAX_TITLE)
        body = clean_text("body", body, MAX_BODY)
        tags = clean_tags(tags)
        evidence = clean_evidence(evidence)
        if binder is not None:
            evidence = binder.bind(evidence)
        by = redact(proposed_by.strip())[:64] if isinstance(proposed_by, str) and proposed_by.strip() else None

        def fn(conn, now):
            if memory_id:
                cur = conn.execute("SELECT * FROM memory WHERE id = ?", (memory_id,))
                row = cur.fetchone()
                m = row_dict(cur, row) if row else None
                if not m or (allowed_scopes is not None and m["scope"] not in allowed_scopes):
                    raise MemoryEngineError("not_found", "La memoria no existe en este proyecto ni es global.")
                mid, mscope, version = m["id"], m["scope"], m["latest_version"] + 1
                conn.execute("UPDATE memory SET latest_version = ?, updated_at = ? WHERE id = ?", (version, now, mid))
            else:
                mid, mscope, version = f"mem_{uuid.uuid4().hex}", scope, 1
                conn.execute("INSERT INTO memory (id, scope, current_version, latest_version, created_at, updated_at) "
                             "VALUES (?, ?, NULL, 1, ?, ?)", (mid, mscope, now, now))
            text = content_canonical(mscope, kind, title, body, tags, evidence)
            h = signing.sha256_hex(text)
            conn.execute(
                "INSERT INTO memory_version (memory_id, version, kind, title, body, tags, evidence, content_hash, "
                "state, proposed_by, proposed_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'proposed', ?, ?)",
                (mid, version, kind, title, body, signing.canonical(tags), signing.canonical(evidence), h, by, now))
            if binder is not None:
                binder.record(conn, mid, version, evidence, now)
            self._audit(conn, now, "client", "propose",
                        {"memory_id": mid, "version": version, "content_hash": h, "scope": mscope, "by": by})
            return {"status": "proposed", "memory_id": mid, "version": version, "scope": mscope,
                    "content_hash": h,
                    "message": "Propuesta registrada. No aparece en búsquedas hasta que una persona la apruebe "
                               f"(.\\ai-context.ps1 memory -Approve {mid})."}

        return self._write(fn)

    def search(self, scopes: tuple[str, ...], query: str, limit: int = 5) -> list[dict]:
        if not isinstance(query, str) or not query.strip():
            raise MemoryEngineError("invalid_argument", "'query' es obligatorio.")
        limit = max(1, min(int(limit), 20))
        marks = ",".join("?" * len(scopes))

        def fn(conn, now):
            keys = self._keys(conn)
            out, seen = [], set()
            for mode in ("and", "or"):
                q = fts_query(query, mode)
                if not q or len(out) >= limit:
                    break
                cur = conn.execute(
                    f"SELECT memory_id, version, bm25(memory_fts, 0, 0, 0, 3.0, 1.0, 2.0) AS rank FROM memory_fts "
                    f"WHERE memory_fts MATCH ? AND scope IN ({marks}) ORDER BY rank LIMIT ?",
                    (q, *scopes, limit * 4))
                for mid, version, rank in cur.fetchall():
                    if mid in seen or len(out) >= limit:
                        continue
                    eff = self._effective(conn, keys, mid)
                    if eff and eff["version"] == int(version) and eff["scope"] in scopes:
                        seen.add(mid)
                        out.append({**self._public(eff), "approved_at": eff["approved_at"],
                                    "score": round(-rank, 4)})
            return out

        return self._read(fn)

    def get(self, scopes: tuple[str, ...] | None, memory_id: str) -> dict | None:
        def fn(conn, now):
            cur = conn.execute("SELECT * FROM memory WHERE id = ?", (memory_id,))
            row = cur.fetchone()
            m = row_dict(cur, row) if row else None
            if not m or (scopes is not None and m["scope"] not in scopes):
                return None
            eff = self._effective(conn, self._keys(conn), memory_id)
            cur = conn.execute("SELECT version, kind, state, content_hash, proposed_by, proposed_at, decided_at, "
                               "revoked_at FROM memory_version WHERE memory_id = ? ORDER BY version", (memory_id,))
            versions = [row_dict(cur, r) for r in cur.fetchall()]
            for ver in versions:
                if ver.pop("revoked_at"):
                    ver["state"] = "revoked"
            return {"memory_id": memory_id, "scope": m["scope"],
                    "approved": ({**self._public(eff), "approved_at": eff["approved_at"]} if eff else None),
                    "versions": versions}

        return self._read(fn)

    def proposals(self, scopes: tuple[str, ...] | None, state: str | None = "proposed", limit: int = 20) -> list[dict]:
        if state not in (None, "proposed", "rejected", "approved", "superseded"):
            raise MemoryEngineError("invalid_argument", "'state' inválido.")
        limit = max(1, min(int(limit), MAX_PAGE))
        where, args = [], []
        if scopes is not None:
            where.append(f"m.scope IN ({','.join('?' * len(scopes))})")
            args.extend(scopes)
        if state:
            where.append("v.state = ?")
            args.append(state)
        sql = ("SELECT v.memory_id, v.version, m.scope, v.kind, v.title, v.state, v.proposed_by, v.proposed_at, "
               "v.decided_at FROM memory_version v JOIN memory m ON m.id = v.memory_id"
               + (" WHERE " + " AND ".join(where) if where else "")
               + " ORDER BY v.proposed_at DESC LIMIT ?")

        def fn(conn, now):
            cur = conn.execute(sql, (*args, limit))
            return [row_dict(cur, r) for r in cur.fetchall()]

        return self._read(fn)

    def recent(self, hours: int = 24) -> dict:
        """Aprobaciones y revocaciones recientes: con una clave sin contraseña, una firma no
        esperada debe verse (docs/fase9-plan.md, bloque A)."""
        def fn(conn, now):
            since = now - int(hours) * 3600 * 1000
            appr = conn.execute("SELECT COUNT(*) FROM approval WHERE decision = 'approved' AND received_at >= ?",
                                (since,)).fetchone()[0]
            rej = conn.execute("SELECT COUNT(*) FROM approval WHERE decision = 'rejected' AND received_at >= ?",
                               (since,)).fetchone()[0]
            rev = conn.execute("SELECT COUNT(*) FROM revocation WHERE received_at >= ?", (since,)).fetchone()[0]
            return {"hours": int(hours), "approved": appr, "rejected": rej, "revoked": rev}

        return self._read(fn)

    def approved_current(self, scopes: tuple[str, ...]) -> list[tuple[str, int]]:
        """(memory_id, versión) de las memorias con versión aprobada vigente en los scopes."""
        marks = ",".join("?" * len(scopes))

        def fn(conn, now):
            return [(r[0], r[1]) for r in conn.execute(
                f"SELECT id, current_version FROM memory WHERE current_version IS NOT NULL AND scope IN ({marks})",
                scopes)]

        return self._read(fn)

    # ------------------------------------------------------------------ #
    # Persona (CLI por docker exec)
    # ------------------------------------------------------------------ #
    def show(self, memory_id: str, version: int | None = None) -> dict:
        """Lo que la persona revisa antes de firmar: el texto canónico exacto y su hash."""
        def fn(conn, now):
            v_no = version
            if v_no is None:
                r = conn.execute("SELECT latest_version FROM memory WHERE id = ?", (memory_id,)).fetchone()
                v_no = r[0] if r else None
            v = self._version(conn, memory_id, v_no) if v_no is not None else None
            if not v:
                raise MemoryEngineError("not_found", "La memoria o la versión no existe.")
            active = conn.execute("SELECT key_id FROM trusted_key WHERE active = 1").fetchone()
            text = content_canonical(v["scope"], v["kind"], v["title"], v["body"],
                                     json.loads(v["tags"]), json.loads(v["evidence"]))
            state = "revoked" if v.get("revoked_at") else v["state"]
            return {"memory_id": memory_id, "version": v["version"], "state": state, "scope": v["scope"],
                    "canonical": text, "content_hash": v["content_hash"],
                    "hash_ok": signing.sha256_hex(text) == v["content_hash"],
                    "proposed_by": v["proposed_by"], "proposed_at": v["proposed_at"],
                    "active_key_id": active[0] if active else None}

        return self._read(fn)

    def apply_decision(self, payload: bytes, signature_hex: str) -> dict:
        """Aprobación, rechazo o revocación firmados por la persona."""
        def fn(conn, now):
            p = self._check_signed(conn, now, payload, signature_hex, "decision")
            decision, mid, version = p.get("decision"), p.get("memory_id"), p.get("version")
            if decision not in ("approved", "rejected", "revoked") or not isinstance(mid, str) \
                    or not isinstance(version, int):
                raise MemoryEngineError("invalid_payload", "decision, memory_id o version inválidos.")
            v = self._version(conn, mid, version)
            if not v:
                raise MemoryEngineError("not_found", "La memoria o la versión no existe.")
            if decision == "revoked":
                return self._revoke(conn, now, p, v, payload, signature_hex)
            return self._decide(conn, now, p, v, decision, payload, signature_hex)

        return self._write(fn)

    def _checked_hash(self, p: dict, v: dict) -> str:
        computed = self._recomputed_hash(v)
        if not (p.get("content_hash") == v["content_hash"] == computed):
            raise MemoryEngineError("hash_mismatch", "El contenido cambió desde que se mostró; revise y firme de nuevo.")
        return computed

    def _decide(self, conn, now: int, p: dict, v: dict, decision: str, payload: bytes, signature_hex: str) -> dict:
        """Aprueba o rechaza una versión propuesta (firma ya verificada por _check_signed)."""
        mid, version = v["memory_id"], v["version"]
        if v["state"] != "proposed":
            raise MemoryEngineError("not_pending", f"La versión está en '{v['state']}'.")
        computed = self._checked_hash(p, v)
        cur_v = conn.execute("SELECT current_version FROM memory WHERE id = ?", (mid,)).fetchone()[0]
        if decision == "approved" and cur_v is not None and cur_v >= version:
            raise MemoryEngineError("obsolete", f"Ya hay una versión aprobada igual o posterior ({cur_v}).")
        conn.execute(
            "INSERT INTO approval (memory_id, version, decision, payload, signature, key_id, nonce, issued_at, "
            "expires_at, received_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (mid, version, decision, payload.decode("utf-8"), signature_hex, p["key_id"], p["nonce"],
             p["issued_at"], p["expires_at"], now))
        conn.execute("UPDATE memory_version SET state = ?, decided_at = ? WHERE memory_id = ? AND version = ?",
                     (decision, now, mid, version))
        if decision == "approved":
            conn.execute("UPDATE memory_version SET state = 'superseded', decided_at = COALESCE(decided_at, ?) "
                         "WHERE memory_id = ? AND version < ? AND state IN ('approved', 'proposed')",
                         (now, mid, version))
            conn.execute("UPDATE memory SET current_version = ?, updated_at = ? WHERE id = ?", (version, now, mid))
            conn.execute("DELETE FROM memory_fts WHERE memory_id = ?", (mid,))
            conn.execute("INSERT INTO memory_fts (memory_id, version, scope, title, body, tags) "
                         "VALUES (?, ?, ?, ?, ?, ?)",
                         (mid, version, v["scope"], v["title"], v["body"], " ".join(json.loads(v["tags"]))))
        self._audit(conn, now, "human", decision,
                    {"memory_id": mid, "version": version, "content_hash": computed,
                     "key_id": p["key_id"], "nonce": p["nonce"]})
        return {"status": "ok", "memory_id": mid, "version": version, "state": decision}

    def _revoke(self, conn, now: int, p: dict, v: dict, payload: bytes, signature_hex: str) -> dict:
        """Revoca la versión aprobada vigente (firma ya verificada por _check_signed)."""
        mid, version = v["memory_id"], v["version"]
        cur_v = conn.execute("SELECT current_version FROM memory WHERE id = ?", (mid,)).fetchone()[0]
        if v["state"] != "approved" or v.get("revoked_at") or cur_v != version:
            raise MemoryEngineError("not_revocable", "Solo se revoca la versión aprobada vigente de una memoria.")
        computed = self._checked_hash(p, v)
        reason = p.get("reason")
        reason = redact(reason.strip())[:500] if isinstance(reason, str) and reason.strip() else None
        conn.execute(
            "INSERT INTO revocation (memory_id, version, payload, signature, key_id, nonce, issued_at, expires_at, "
            "received_at, reason) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (mid, version, payload.decode("utf-8"), signature_hex, p["key_id"], p["nonce"], p["issued_at"],
             p["expires_at"], now, reason))
        conn.execute("UPDATE memory_version SET revoked_at = ? WHERE memory_id = ? AND version = ?",
                     (now, mid, version))
        conn.execute("UPDATE memory SET current_version = NULL, updated_at = ? WHERE id = ?", (now, mid))
        conn.execute("DELETE FROM memory_fts WHERE memory_id = ?", (mid,))
        self._audit(conn, now, "human", "revoked",
                    {"memory_id": mid, "version": version, "content_hash": computed, "key_id": p["key_id"],
                     "nonce": p["nonce"], "reason": reason})
        return {"status": "ok", "memory_id": mid, "version": version, "state": "revoked"}

    # ------------------------------------------------------------------ #
    # Diagnóstico
    # ------------------------------------------------------------------ #
    def verify_audit(self) -> dict:
        def fn(conn, now):
            prev, n = GENESIS, 0
            for id_, at, actor, action, entry, prev_hash, h in conn.execute(
                    "SELECT id, at, actor, action, entry, prev_hash, hash FROM audit ORDER BY id"):
                n += 1
                try:
                    e = json.loads(entry)
                    consistent = e.get("at") == at and e.get("actor") == actor and e.get("action") == action
                except ValueError:
                    consistent = False
                if prev_hash != prev or signing.sha256_hex(prev_hash + entry) != h or not consistent:
                    return {"ok": False, "entries": n, "broken_at": id_}
                prev = h
            return {"ok": True, "entries": n, "head": prev}

        return self._read(fn)

    def stats(self) -> dict:
        def fn(conn, now):
            keys = self._keys(conn)
            counts = dict(conn.execute(
                "SELECT CASE WHEN revoked_at IS NOT NULL THEN 'revoked' ELSE state END AS s, COUNT(*) "
                "FROM memory_version GROUP BY s").fetchall())
            ids = [r[0] for r in conn.execute("SELECT id FROM memory WHERE current_version IS NOT NULL")]
            valid = sum(1 for mid in ids if self._effective(conn, keys, mid))
            return {"versions": counts, "approved_memories": len(ids), "approved_verified": valid}

        out = self._read(fn)
        out["recent_24h"] = self.recent(24)
        return out
