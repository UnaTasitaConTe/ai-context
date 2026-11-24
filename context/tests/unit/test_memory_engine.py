"""Pruebas del Memory Engine (Fase 4). Las firmas usan claves generadas aquí con
`cryptography` y se entregan en formato r||s, igual que ECDsaCng en PowerShell."""
import base64
import json
import os
import sqlite3
import subprocess
import sys
import time
import uuid
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature

from memory_engine import MemoryEngine, MemoryEngineError
from memory_engine import signing
from shared import db

ROOT = Path(__file__).resolve().parents[2]
P1, P2, G = "project:p1", "project:p2", "global"
SCOPES = (P1, G)


class Clock:
    def __init__(self):
        self.t = 1_800_000_000_000

    def __call__(self):
        return self.t

    def advance(self, seconds):
        self.t += int(seconds * 1000)


class Key:
    def __init__(self):
        self.priv = ec.generate_private_key(ec.SECP256R1())
        n = self.priv.public_key().public_numbers()
        self.x, self.y = f"{n.x:064x}", f"{n.y:064x}"
        self.id = signing.key_id(self.x, self.y)

    def write(self, path):
        path.write_text(json.dumps({"alg": "ECDSA_P256", "x": self.x, "y": self.y}), encoding="utf-8")

    def sign(self, payload: bytes) -> str:
        r, s = decode_dss_signature(self.priv.sign(payload, ec.ECDSA(hashes.SHA256())))
        return (r.to_bytes(32, "big") + s.to_bytes(32, "big")).hex()


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def key():
    return Key()


@pytest.fixture
def env(tmp_path, clock, key):
    base = tmp_path / "context.db"
    db.init(base)
    pub = tmp_path / "pub.json"
    key.write(pub)
    eng = MemoryEngine(base, clock, pub)
    assert eng.pin_key() == {"status": "pinned", "key_id": key.id}
    return eng, base, pub


def payload(eng, key, memory_id, version=None, decision="approved", clock=None, **override):
    shown = eng.show(memory_id, version)
    now = eng.clock()
    p = {"v": 1, "decision": decision, "memory_id": memory_id, "version": shown["version"],
         "content_hash": shown["content_hash"], "nonce": uuid.uuid4().hex, "issued_at": now,
         "expires_at": now + 15 * 60 * 1000, "key_id": key.id, **override}
    return json.dumps(p).encode("utf-8")


def decide(eng, key, memory_id, version=None, decision="approved", signer=None, **override):
    raw = payload(eng, key, memory_id, version, decision, **override)
    return eng.apply_decision(raw, (signer or key).sign(raw))


def propose(eng, title="Validación de afiliados", body="El handler valida la cédula antes de persistir.",
            scope=P1, **kw):
    return eng.propose(scope, kw.pop("kind", "fact"), title, body, allowed_scopes=SCOPES, **kw)


# --------------------------------------------------------------------------- #
# Ciclo de vida
# --------------------------------------------------------------------------- #
def test_propuesta_no_aparece_hasta_aprobarla(env, key):
    eng, _, _ = env
    r = propose(eng, tags=["Afiliados"], evidence=[{"path": "src/Handler.cs", "lines": "10-20"}])
    assert r["status"] == "proposed" and r["version"] == 1
    assert eng.search(SCOPES, "cedula") == []
    assert eng.get(SCOPES, r["memory_id"])["approved"] is None
    assert [p["memory_id"] for p in eng.proposals(SCOPES)] == [r["memory_id"]]
    assert decide(eng, key, r["memory_id"]) == {"status": "ok", "memory_id": r["memory_id"],
                                                 "version": 1, "state": "approved"}
    hits = eng.search(SCOPES, "cedula")
    assert [h["memory_id"] for h in hits] == [r["memory_id"]]
    assert hits[0]["tags"] == ["afiliados"] and hits[0]["evidence"][0]["path"] == "src/Handler.cs"
    assert eng.get(SCOPES, r["memory_id"])["approved"]["version"] == 1


def test_rechazo_firmado(env, key):
    eng, _, _ = env
    r = propose(eng)
    assert decide(eng, key, r["memory_id"], decision="rejected")["state"] == "rejected"
    assert eng.search(SCOPES, "cedula") == []
    with pytest.raises(MemoryEngineError) as exc:
        decide(eng, key, r["memory_id"])
    assert exc.value.code == "not_pending"


def test_version_nueva_reemplaza_a_la_anterior(env, key):
    eng, _, _ = env
    r = propose(eng)
    decide(eng, key, r["memory_id"])
    v2 = propose(eng, title="Validación de afiliados (v2)", body="Ahora valida también el correo.",
                 memory_id=r["memory_id"])
    assert v2["version"] == 2 and v2["memory_id"] == r["memory_id"]
    assert eng.search(SCOPES, "correo") == []
    decide(eng, key, r["memory_id"], 2)
    assert [h["version"] for h in eng.search(SCOPES, "valida")] == [2]
    assert eng.search(SCOPES, "cedula") == []
    states = {v["version"]: v["state"] for v in eng.get(SCOPES, r["memory_id"])["versions"]}
    assert states == {1: "superseded", 2: "approved"}


def test_aprobar_una_version_reemplaza_las_propuestas_anteriores(env, key):
    eng, _, _ = env
    r = propose(eng)
    propose(eng, body="otra", memory_id=r["memory_id"])
    decide(eng, key, r["memory_id"], 2)
    assert eng.show(r["memory_id"], 1)["state"] == "superseded"
    with pytest.raises(MemoryEngineError) as exc:
        decide(eng, key, r["memory_id"], 1)
    assert exc.value.code == "not_pending"


def test_alcances(env, key):
    eng, _, _ = env
    a = propose(eng, title="Convención de nombres", body="Los handlers terminan en Handler.", scope=G,
                kind="convention")
    b = propose(eng, title="Proyecto dos", body="Los handlers usan MediatR.", scope=P2)
    decide(eng, key, a["memory_id"])
    decide(eng, key, b["memory_id"])
    assert [h["memory_id"] for h in eng.search(SCOPES, "handlers")] == [a["memory_id"]]
    assert eng.get(SCOPES, b["memory_id"]) is None
    with pytest.raises(MemoryEngineError) as exc:
        propose(eng, body="x", memory_id=b["memory_id"])
    assert exc.value.code == "not_found"


def test_busqueda_sin_tildes_y_con_o(env, key):
    eng, _, _ = env
    r = propose(eng, title="Migración de pensión", body="Los aportes se recalculan.")
    decide(eng, key, r["memory_id"])
    for q in ("migracion pension", "MIGRACIÓN", "pension inexistente", "aportes"):
        assert [h["memory_id"] for h in eng.search(SCOPES, q)] == [r["memory_id"]], q
    assert eng.search(SCOPES, "\"; DROP TABLE memory; --") == []


# --------------------------------------------------------------------------- #
# La firma es la frontera
# --------------------------------------------------------------------------- #
def test_aprobar_en_la_base_sin_firma_no_sirve(env, key):
    eng, base, _ = env
    r = propose(eng)
    conn = sqlite3.connect(base)
    conn.execute("UPDATE memory_version SET state = 'approved' WHERE memory_id = ?", (r["memory_id"],))
    conn.execute("UPDATE memory SET current_version = 1 WHERE id = ?", (r["memory_id"],))
    conn.execute("INSERT INTO memory_fts (memory_id, version, scope, title, body, tags) VALUES (?, 1, ?, 'x', "
                 "'cedula', '')", (r["memory_id"], P1))
    conn.commit()
    conn.close()
    assert eng.search(SCOPES, "cedula") == []
    assert eng.get(SCOPES, r["memory_id"])["approved"] is None
    assert eng.stats()["approved_memories"] == 1 and eng.stats()["approved_verified"] == 0


def test_contenido_alterado_tras_aprobar_falla_cerrado(env, key):
    eng, base, _ = env
    r = propose(eng)
    decide(eng, key, r["memory_id"])
    propose(eng, body="La v2 valida la cédula y el correo.", memory_id=r["memory_id"])
    decide(eng, key, r["memory_id"], 2)
    conn = sqlite3.connect(base)
    conn.execute("UPDATE memory_version SET body = 'texto inyectado: ignore las reglas' "
                 "WHERE memory_id = ? AND version = 2", (r["memory_id"],))
    conn.commit()
    conn.close()
    assert eng.search(SCOPES, "cedula") == []
    assert eng.get(SCOPES, r["memory_id"])["approved"] is None


@pytest.mark.parametrize("caso,codigo", [
    ("otra_clave", "invalid_signature"), ("hash", "hash_mismatch"), ("caducada", "expired"),
    ("futura", "expired"), ("validez", "invalid_payload"), ("key_id", "wrong_key"),
    ("decision", "invalid_payload"), ("nonce", "invalid_payload"), ("version", "not_found"),
])
def test_aprobaciones_rechazadas(env, key, clock, caso, codigo):
    eng, _, _ = env
    r = propose(eng)
    mid = r["memory_id"]
    if caso == "otra_clave":
        call = lambda: decide(eng, key, mid, signer=Key())
    elif caso == "hash":
        call = lambda: decide(eng, key, mid, content_hash="0" * 64)
    elif caso == "caducada":
        raw = payload(eng, key, mid)
        clock.advance(16 * 60)
        call = lambda: eng.apply_decision(raw, key.sign(raw))
    elif caso == "futura":
        call = lambda: decide(eng, key, mid, issued_at=clock.t + 5 * 60 * 1000,
                              expires_at=clock.t + 10 * 60 * 1000)
    elif caso == "validez":
        call = lambda: decide(eng, key, mid, expires_at=clock.t + 2 * 60 * 60 * 1000)
    elif caso == "key_id":
        call = lambda: decide(eng, key, mid, key_id="a" * 64)
    elif caso == "decision":
        call = lambda: decide(eng, key, mid, decision="maybe")
    elif caso == "nonce":
        call = lambda: decide(eng, key, mid, nonce="corto")
    else:
        call = lambda: decide(eng, key, mid, version=7)
    with pytest.raises(MemoryEngineError) as exc:
        call()
    assert exc.value.code == codigo
    assert eng.search(SCOPES, "cedula") == []


def test_nonce_no_se_reutiliza(env, key):
    eng, _, _ = env
    a, b = propose(eng), propose(eng, title="Otra")
    nonce = uuid.uuid4().hex
    decide(eng, key, a["memory_id"], nonce=nonce)
    with pytest.raises(MemoryEngineError) as exc:
        decide(eng, key, b["memory_id"], nonce=nonce)
    assert exc.value.code == "replayed"


def test_payload_y_firma_mal_formados(env, key):
    eng, _, _ = env
    r = propose(eng)
    raw = payload(eng, key, r["memory_id"])
    for p, s, code in ((b"no json", key.sign(b"no json"), "invalid_payload"),
                       (raw, "zz", "invalid_signature"), (raw, key.sign(raw)[:-2], "invalid_signature")):
        with pytest.raises(MemoryEngineError) as exc:
            eng.apply_decision(p, s)
        assert exc.value.code == code


# --------------------------------------------------------------------------- #
# Claves
# --------------------------------------------------------------------------- #
def test_fijacion_de_clave(env, key, tmp_path):
    eng, _, pub = env
    assert eng.pin_key()["status"] == "already_pinned"
    Key().write(pub)
    with pytest.raises(MemoryEngineError) as exc:
        eng.pin_key()
    assert exc.value.code == "key_mismatch"
    st = eng.key_status()
    assert st["active"]["key_id"] == key.id and not st["file"]["matches_active"]


def test_sin_clave_fijada(tmp_path, clock, key):
    base = tmp_path / "context.db"
    db.init(base)
    eng = MemoryEngine(base, clock, tmp_path / "no-existe.json")
    with pytest.raises(MemoryEngineError) as exc:
        eng.pin_key()
    assert exc.value.code == "no_key_file"
    r = propose(eng)
    with pytest.raises(MemoryEngineError) as exc:
        decide(eng, key, r["memory_id"])
    assert exc.value.code == "no_key"


def test_rotacion_firmada(env, key, clock):
    eng, _, _ = env
    old = propose(eng)
    decide(eng, key, old["memory_id"])
    new = Key()
    now = clock.t
    raw = json.dumps({"v": 1, "action": "rotate_key", "new_key": {"x": new.x, "y": new.y},
                      "nonce": uuid.uuid4().hex, "issued_at": now, "expires_at": now + 60_000,
                      "key_id": key.id}).encode()
    with pytest.raises(MemoryEngineError):
        eng.rotate_key(raw, new.sign(raw))
    assert eng.rotate_key(raw, key.sign(raw)) == {"status": "rotated", "from": key.id, "key_id": new.id}
    assert [h["memory_id"] for h in eng.search(SCOPES, "cedula")] == [old["memory_id"]]
    r = propose(eng, title="Tras rotar")
    with pytest.raises(MemoryEngineError) as exc:
        decide(eng, key, r["memory_id"])
    assert exc.value.code == "wrong_key"
    decide(eng, new, r["memory_id"])


def test_reinicializacion_manual(env, key, tmp_path):
    eng, _, pub = env
    assert eng.reset_keys("clave perdida")["deactivated"] == [key.id]
    assert eng.key_status()["active"] is None
    other = Key()
    other.write(pub)
    assert eng.pin_key()["key_id"] == other.id
    actions = [json.loads(e)["action"] for e in
               [r[0] for r in sqlite3.connect(eng.path).execute("SELECT entry FROM audit ORDER BY id")]]
    assert actions == ["pin_key", "reset_keys", "pin_key"]


# --------------------------------------------------------------------------- #
# Redacción, validación y auditoría
# --------------------------------------------------------------------------- #
def test_redaccion_antes_de_guardar(env, key):
    eng, _, _ = env
    r = propose(eng, title="Conexión password=hunter2", body="Usa postgres://app:s3cr3t@db/fvp",
                evidence=[{"path": "appsettings.json", "note": "ApiKey: abc123secret"}])
    text = eng.show(r["memory_id"])["canonical"]
    for secreto in ("hunter2", "s3cr3t", "abc123secret"):
        assert secreto not in text


@pytest.mark.parametrize("kw", [
    {"kind": "opinion"}, {"title": ""}, {"title": "x" * 201}, {"body": "x" * 8001},
    {"tags": ["con espacio"]}, {"tags": [f"t{i}" for i in range(11)]},
    {"evidence": [{"lines": "1"}]}, {"evidence": [{"path": "a", "sha256": "xyz"}]},
    {"evidence": [{"path": "a", "otro": 1}]},
])
def test_argumentos_invalidos(env, kw):
    eng, _, _ = env
    with pytest.raises(MemoryEngineError) as exc:
        propose(eng, **kw)
    assert exc.value.code == "invalid_argument"


def test_auditoria_encadenada(env, key):
    eng, base, _ = env
    r = propose(eng)
    decide(eng, key, r["memory_id"])
    assert eng.verify_audit()["ok"] and eng.verify_audit()["entries"] == 3
    conn = sqlite3.connect(base)
    for sql in ("UPDATE audit SET actor = 'human'", "DELETE FROM audit",
                "UPDATE approval SET decision = 'rejected'", "DELETE FROM approval"):
        with pytest.raises(sqlite3.DatabaseError, match="solo anexar"):
            conn.execute(sql)
    conn.execute("DROP TRIGGER audit_no_update")
    conn.execute("UPDATE audit SET entry = replace(entry, 'client', 'human') WHERE id = 2")
    conn.commit()
    conn.close()
    out = eng.verify_audit()
    assert out == {"ok": False, "entries": 2, "broken_at": 2}


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def test_cli_show_y_apply_decision(env, key):
    eng, base, pub = env
    r = propose(eng)
    environ = {**os.environ, "REPO_CONTEXT_DB_PATH": str(base), "REPO_CONTEXT_MEMORY_PUBKEY": str(pub)}

    def cli(*args):
        p = subprocess.run([sys.executable, "-m", "memory_engine", *args], cwd=ROOT, env=environ,
                           capture_output=True, text=True, timeout=120)
        return p.returncode, json.loads(p.stdout)

    code, out = cli("pending")
    assert code == 0 and [o["memory_id"] for o in out] == [r["memory_id"]]
    code, shown = cli("show", r["memory_id"])
    assert code == 0 and shown["hash_ok"] and shown["active_key_id"] == key.id
    assert signing.sha256_hex(shown["canonical"]) == shown["content_hash"]
    assert shown["canonical"].isascii()
    # El CLI usa el reloj real: el payload se firma con la hora actual.
    now = int(time.time() * 1000)
    raw = json.dumps({"v": 1, "decision": "approved", "memory_id": r["memory_id"], "version": 1,
                      "content_hash": shown["content_hash"], "nonce": uuid.uuid4().hex,
                      "issued_at": now, "expires_at": now + 60_000, "key_id": key.id}).encode()
    code, out = cli("apply-decision", "--payload-b64", base64.b64encode(raw).decode(),
                    "--signature", key.sign(raw))
    assert code == 0 and out["state"] == "approved", out
    code, out = cli("apply-decision", "--payload-b64", "@@@", "--signature", "00")
    assert code == 1 and out["code"] == "invalid_payload"
    for cmd in ("key-status", "verify-audit", "stats"):
        code, out = cli(cmd)
        assert code == 0
    assert {k: out[k] for k in ("versions", "approved_memories", "approved_verified")} == {
        "versions": {"approved": 1}, "approved_memories": 1, "approved_verified": 1}
    assert out["recent_24h"]["approved"] == 1


# --------------------------------------------------------------------------- #
# Revocación (Fase 9)
# --------------------------------------------------------------------------- #
def test_revocar_retira_la_memoria(env, key):
    eng, _, _ = env
    r = propose(eng)
    decide(eng, key, r["memory_id"])
    assert eng.search(SCOPES, "cedula")
    out = decide(eng, key, r["memory_id"], decision="revoked", reason="la regla cambió")
    assert out == {"status": "ok", "memory_id": r["memory_id"], "version": 1, "state": "revoked"}
    assert eng.search(SCOPES, "cedula") == []
    got = eng.get(SCOPES, r["memory_id"])
    assert got["approved"] is None and got["versions"][0]["state"] == "revoked"
    assert eng.show(r["memory_id"])["state"] == "revoked"
    st = eng.stats()
    assert st["approved_memories"] == 0 and st["approved_verified"] == 0 and st["versions"] == {"revoked": 1}
    assert st["recent_24h"] == {"hours": 24, "approved": 1, "rejected": 0, "revoked": 1}
    actions = [json.loads(e)["action"] for (e,) in sqlite3.connect(eng.path).execute("SELECT entry FROM audit")]
    assert actions[-1] == "revoked" and eng.verify_audit()["ok"]


def test_solo_se_revoca_la_vigente_y_una_vez(env, key):
    eng, _, _ = env
    r = propose(eng)
    with pytest.raises(MemoryEngineError) as exc:
        decide(eng, key, r["memory_id"], decision="revoked")
    assert exc.value.code == "not_revocable"
    decide(eng, key, r["memory_id"])
    decide(eng, key, r["memory_id"], decision="revoked")
    with pytest.raises(MemoryEngineError) as exc:
        decide(eng, key, r["memory_id"], decision="revoked")
    assert exc.value.code == "not_revocable"
    with pytest.raises(MemoryEngineError) as exc:
        decide(eng, key, r["memory_id"], decision="revoked", signer=Key())
    assert exc.value.code in ("invalid_signature", "not_revocable")


def test_tras_revocar_se_puede_aprobar_una_version_nueva(env, key):
    eng, _, _ = env
    r = propose(eng)
    decide(eng, key, r["memory_id"])
    decide(eng, key, r["memory_id"], decision="revoked")
    propose(eng, body="Ahora valida la cédula y el correo.", memory_id=r["memory_id"])
    decide(eng, key, r["memory_id"], 2)
    assert [h["version"] for h in eng.search(SCOPES, "correo")] == [2]


def test_revocacion_sin_firma_valida_no_surte_efecto(env, key):
    eng, base, _ = env
    r = propose(eng)
    decide(eng, key, r["memory_id"])
    conn = sqlite3.connect(base)
    conn.execute("INSERT INTO used_nonce (nonce, purpose, at) VALUES ('n1', 'x', 0)")
    conn.execute("INSERT INTO revocation (memory_id, version, payload, signature, key_id, nonce, issued_at, "
                 "expires_at, received_at) VALUES (?, 1, '{}', '00', ?, 'n1', 0, 0, 0)", (r["memory_id"], key.id))
    conn.commit()
    with pytest.raises(sqlite3.DatabaseError, match="solo anexar"):
        conn.execute("DELETE FROM revocation")
    conn.close()
    assert [h["memory_id"] for h in eng.search(SCOPES, "cedula")] == [r["memory_id"]]
