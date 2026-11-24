"""Pruebas del Invalidation Engine (Fase 5) con un índice falso; sin Valkey ni red."""
import json
import sqlite3
import uuid
from pathlib import Path

import pytest

from invalidation_engine import Binder, InvalidationEngine, InvalidationError, memory_subject, normalize_path
from memory_engine import MemoryEngine
from repo_context import mcp_server
from repo_context.server import common, engines
from shared import config as shared_config
from shared import db
from test_memory_engine import Clock, Key

P1, G = "project:p1", "global"
SCOPES = (P1, G)


class FakeIndex:
    def __init__(self):
        self.files: dict[str, dict[str, str]] = {}
        self.versions: dict[str, int] = {}
        self.down: set[str] = set()
        self.calls = 0

    def put(self, project, path, sha):
        self.files.setdefault(project, {})[path] = sha
        self.versions[project] = self.versions.get(project, 0) + 1

    def drop(self, project, path):
        del self.files[project][path]
        self.versions[project] += 1

    def lookup(self, project, paths):
        self.calls += 1
        if project in self.down or project not in self.files:
            return None
        by_key = {normalize_path(p): p for p in self.files[project]}
        out = {}
        for p in paths:
            k = normalize_path(p)
            if k in by_key:
                out[k] = {"path": by_key[k], "sha256": self.files[project][by_key[k]]}
        return out

    def index_version(self, project):
        return None if project in self.down else str(self.versions.get(project, 0))

    # Fase 9: fragmentos por archivo [(inicio, fin, texto)]; el sha del archivo se deriva del texto.
    def put_chunks(self, project, path, chunks):
        self.texts = getattr(self, "texts", {})
        self.texts.setdefault(project, {})[path] = chunks
        self.put(project, path, ("c" + str(abs(hash(tuple(chunks)))) * 64)[:64])

    def chunks(self, project, path):
        texts = getattr(self, "texts", {})
        if project in self.down or path not in texts.get(project, {}):
            return None
        return [{"start_line": a, "end_line": b, "text": t} for a, b, t in texts[project][path]]


SHA = {n: (n * 64)[:64] for n in "abcdef"}


@pytest.fixture
def idx():
    i = FakeIndex()
    i.put("p1", "src/Afiliados/Handler.cs", SHA["a"])
    i.put("p1", "src/Pensiones/Calculo.cs", SHA["b"])
    i.put("p2", "lib/Comun.cs", SHA["c"])
    return i


@pytest.fixture
def env(tmp_path, idx):
    base = tmp_path / "context.db"
    db.init(base)
    clock = Clock()
    inv = InvalidationEngine(base, idx, clock)
    key = Key()
    pub = tmp_path / "pub.json"
    key.write(pub)
    mem = MemoryEngine(base, clock, pub)
    mem.pin_key()
    return inv, mem, key, base, idx


def approve(mem, key, memory_id, version=None):
    shown = mem.show(memory_id, version)
    now = mem.clock()
    raw = json.dumps({"v": 1, "decision": "approved", "memory_id": memory_id, "version": shown["version"],
                      "content_hash": shown["content_hash"], "nonce": uuid.uuid4().hex, "issued_at": now,
                      "expires_at": now + 60_000, "key_id": key.id}).encode()
    return mem.apply_decision(raw, key.sign(raw))


def propose(mem, inv, paths, project="p1", scope=P1, memory_id=None, body="El handler valida la cédula."):
    ev = [{"path": p} for p in paths]
    return mem.propose(scope, "fact", "Regla", body, evidence=ev, memory_id=memory_id,
                       allowed_scopes=SCOPES, binder=Binder(inv, project))


def state(inv, memory_id, version=1):
    s = memory_subject(memory_id, version)
    return inv.evaluate([s])[s]


# --------------------------------------------------------------------------- #
# Ligar
# --------------------------------------------------------------------------- #
def test_ligar_fija_proyecto_ruta_del_indice_y_sha(env):
    inv, *_ = env
    out = inv.bind("p1", [{"path": ".\\SRC\\afiliados\\handler.cs", "lines": "10-20"}])
    assert out == [{"path": "src/Afiliados/Handler.cs", "lines": "10-20", "project": "p1", "sha256": SHA["a"]}]


@pytest.mark.parametrize("evidencia,codigo", [
    ([{"path": "src/NoExiste.cs"}], "evidence_not_indexed"),
    ([{"path": "src/Afiliados/Handler.cs", "sha256": SHA["f"]}], "evidence_outdated"),
])
def test_ligar_rechaza(env, evidencia, codigo):
    inv, *_ = env
    with pytest.raises(InvalidationError) as exc:
        inv.bind("p1", evidencia)
    assert exc.value.code == codigo


def test_ligar_sin_indice(env, idx):
    inv, *_ = env
    idx.down.add("p1")
    with pytest.raises(InvalidationError) as exc:
        inv.bind("p1", [{"path": "src/Afiliados/Handler.cs"}])
    assert exc.value.code == "index_unavailable"
    assert inv.bind("p1", []) == []


def test_la_ligadura_queda_dentro_del_contenido_firmado(env):
    inv, mem, key, *_ = env
    r = propose(mem, inv, ["src/Afiliados/Handler.cs"])
    canon = json.loads(mem.show(r["memory_id"])["canonical"])
    assert canon["evidence"] == [{"path": "src/Afiliados/Handler.cs", "project": "p1", "sha256": SHA["a"]}]
    with pytest.raises(Exception):
        mem.propose(P1, "fact", "t", "b", evidence=[{"path": "x", "project": "p9"}], allowed_scopes=SCOPES)


def test_propuesta_rechazada_no_deja_nada(env):
    inv, mem, _, base, _ = env
    with pytest.raises(InvalidationError):
        propose(mem, inv, ["src/Afiliados/Handler.cs", "src/NoExiste.cs"])
    conn = sqlite3.connect(base)
    assert conn.execute("SELECT COUNT(*) FROM memory").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM binding").fetchone()[0] == 0
    conn.close()


# --------------------------------------------------------------------------- #
# Evaluar
# --------------------------------------------------------------------------- #
def test_estados(env, idx):
    inv, mem, *_ = env
    a = propose(mem, inv, ["src/Afiliados/Handler.cs"])
    sin = mem.propose(P1, "fact", "Sin evidencia", "x", allowed_scopes=SCOPES, binder=Binder(inv, "p1"))
    assert state(inv, a["memory_id"]) == {"state": "fresh", "reasons": []}
    assert state(inv, sin["memory_id"])["state"] == "unbound"
    idx.put("p1", "src/Afiliados/Handler.cs", SHA["d"])
    assert state(inv, a["memory_id"]) == {"state": "stale", "reasons": [
        {"project": "p1", "path": "src/Afiliados/Handler.cs", "expected": SHA["a"], "actual": SHA["d"]}]}
    idx.put("p1", "src/Afiliados/Handler.cs", SHA["a"])
    assert state(inv, a["memory_id"])["state"] == "fresh"
    idx.drop("p1", "src/Afiliados/Handler.cs")
    assert state(inv, a["memory_id"])["reasons"][0]["actual"] is None
    idx.down.add("p1")
    assert state(inv, a["memory_id"]) == {"state": "unknown", "reasons": []}


def test_sin_falsos_positivos(env, idx):
    inv, mem, *_ = env
    a = propose(mem, inv, ["src/Afiliados/Handler.cs"])
    b = propose(mem, inv, ["src/Pensiones/Calculo.cs"])
    idx.put("p1", "src/Pensiones/Calculo.cs", SHA["e"])
    assert state(inv, a["memory_id"])["state"] == "fresh"
    assert state(inv, b["memory_id"])["state"] == "stale"


def test_varias_evidencias_basta_una(env, idx):
    inv, mem, *_ = env
    r = propose(mem, inv, ["src/Afiliados/Handler.cs", "src/Pensiones/Calculo.cs"])
    idx.put("p1", "src/Pensiones/Calculo.cs", SHA["e"])
    s = state(inv, r["memory_id"])
    assert s["state"] == "stale" and [x["path"] for x in s["reasons"]] == ["src/Pensiones/Calculo.cs"]


def test_memoria_global_se_evalua_contra_el_proyecto_de_su_evidencia(env, idx):
    inv, mem, *_ = env
    r = propose(mem, inv, ["lib/Comun.cs"], project="p2", scope=G)
    idx.put("p1", "src/Afiliados/Handler.cs", SHA["e"])
    assert state(inv, r["memory_id"])["state"] == "fresh"
    idx.put("p2", "lib/Comun.cs", SHA["f"])
    assert state(inv, r["memory_id"])["state"] == "stale"


def test_version_nueva_vuelve_a_fresh(env, idx):
    inv, mem, key, *_ = env
    r = propose(mem, inv, ["src/Afiliados/Handler.cs"])
    approve(mem, key, r["memory_id"])
    idx.put("p1", "src/Afiliados/Handler.cs", SHA["d"])
    assert state(inv, r["memory_id"], 1)["state"] == "stale"
    v2 = propose(mem, inv, ["src/Afiliados/Handler.cs"], memory_id=r["memory_id"], body="Ahora también el correo.")
    approve(mem, key, r["memory_id"], 2)
    assert state(inv, r["memory_id"], 2)["state"] == "fresh"
    assert v2["version"] == 2


# --------------------------------------------------------------------------- #
# Invalidación por fragmento (Fase 9)
# --------------------------------------------------------------------------- #
CS = "src/Svc.cs"
ORIG = [(1, 5, "using X;"), (6, 20, "public bool Validar() => true;"), (21, 40, "public void Otro() {}")]


def test_ligar_con_lineas_guarda_los_fragmentos_citados(env, idx):
    inv, mem, *_ = env
    idx.put_chunks("p1", CS, ORIG)
    (e,) = inv.bind("p1", [{"path": CS, "lines": "8-12"}])
    assert len(e["chunks"]) == 1
    (e2,) = inv.bind("p1", [{"path": CS, "lines": "L4-L22"}])
    assert len(e2["chunks"]) == 3
    (e3,) = inv.bind("p1", [{"path": CS}])
    assert "chunks" not in e3


def test_cambio_fuera_del_fragmento_no_invalida(env, idx):
    inv, mem, *_ = env
    idx.put_chunks("p1", CS, ORIG)
    r = propose(mem, inv, [CS])
    r2 = mem.propose(P1, "fact", "Validar", "Validar devuelve true.", evidence=[{"path": CS, "lines": "8-12"}],
                     allowed_scopes=SCOPES, binder=Binder(inv, "p1"))
    idx.put_chunks("p1", CS, [ORIG[0], ORIG[1], (21, 40, "public void Otro() { cambio(); }")])
    assert state(inv, r["memory_id"])["state"] == "stale"          # sin líneas: archivo completo
    assert state(inv, r2["memory_id"])["state"] == "fresh"         # el fragmento citado no cambió
    idx.put_chunks("p1", CS, [(1, 9, "using X;\nusing Y;"), (10, 24, ORIG[1][2]), ORIG[2]])
    assert state(inv, r2["memory_id"])["state"] == "fresh"         # se movió, pero es el mismo texto
    idx.put_chunks("p1", CS, [ORIG[0], (6, 20, "public bool Validar() => false;"), ORIG[2]])
    s = state(inv, r2["memory_id"])
    assert s["state"] == "stale" and s["reasons"][0]["chunks_changed"] == 1


def test_lineas_que_no_se_entienden_usan_el_archivo(env, idx):
    from invalidation_engine.engine import parse_lines
    assert parse_lines("40-58") == (40, 58) and parse_lines("L58-L40") == (40, 58) and parse_lines("7") == (7, 7)
    assert parse_lines("toda la clase") is None and parse_lines(None) is None


# --------------------------------------------------------------------------- #
# Barrido y eventos
# --------------------------------------------------------------------------- #
def test_barrido_solo_lo_que_cambio_y_eventos(env, idx):
    inv, mem, *_ = env
    a = propose(mem, inv, ["src/Afiliados/Handler.cs"])
    c = propose(mem, inv, ["lib/Comun.cs"], project="p2", scope=G)
    first = inv.sweep()
    assert first == {"projects": 2, "subjects": 2, "changes": 2}
    assert inv.sweep() == {"projects": 0, "subjects": 0, "changes": 0}
    idx.put("p1", "src/Afiliados/Handler.cs", SHA["d"])
    assert inv.sweep() == {"projects": 1, "subjects": 1, "changes": 1}
    ev = inv.events(memory_subject(a["memory_id"], 1))
    assert [(e["from_state"], e["to_state"]) for e in ev] == [("fresh", "stale"), (None, "fresh")]
    assert ev[0]["reasons"][0]["actual"] == SHA["d"]
    idx.put("p1", "src/Pensiones/Calculo.cs", SHA["e"])
    assert inv.sweep()["changes"] == 0
    assert [e["to_state"] for e in inv.events(memory_subject(c["memory_id"], 1))] == ["fresh"]


def test_eventos_solo_anexar(env):
    inv, mem, _, base, _ = env
    propose(mem, inv, ["src/Afiliados/Handler.cs"])
    inv.sweep()
    conn = sqlite3.connect(base)
    for sql in ("UPDATE invalidation_event SET to_state = 'fresh'", "DELETE FROM invalidation_event"):
        with pytest.raises(sqlite3.DatabaseError, match="solo anexar"):
            conn.execute(sql)
    conn.close()


# --------------------------------------------------------------------------- #
# Tools MCP
# --------------------------------------------------------------------------- #
def test_busqueda_excluye_stale_salvo_que_se_pida(env, idx, monkeypatch):
    inv, mem, key, base, _ = env
    monkeypatch.setattr(shared_config, "DB_PATH", str(base))
    monkeypatch.setattr(engines, "_MEMORY", mem)
    monkeypatch.setattr(engines, "_INVALIDATION", inv)
    monkeypatch.setattr(common, "active_project",
                        lambda ws=None: (Path("C:/REPOSITORIOS/p1"), {"status": "active", "project": {"id": "p1"}}))
    r = mcp_server.memory_propose_tool("Regla de cédula", "El handler valida la cédula.", "fact",
                                       evidence=[{"path": "src/Afiliados/Handler.cs"}])
    assert r["status"] == "proposed"
    bad = mcp_server.memory_propose_tool("x", "y", "fact", evidence=[{"path": "no/existe.cs"}])
    assert bad["code"] == "evidence_not_indexed"
    approve(mem, key, r["memory_id"])
    s = mcp_server.memory_search_tool("cedula")
    assert [m["freshness"] for m in s["memories"]] == ["fresh"] and s["stale_hidden"] == 0
    idx.put("p1", "src/Afiliados/Handler.cs", SHA["d"])
    s = mcp_server.memory_search_tool("cedula")
    assert s["memories"] == [] and s["stale_hidden"] == 1
    s = mcp_server.memory_search_tool("cedula", include_stale=True)
    assert s["memories"][0]["freshness"] == "stale" and s["memories"][0]["stale_reasons"][0]["actual"] == SHA["d"]
    g = mcp_server.memory_get_tool(r["memory_id"])
    assert g["memory"]["approved"]["freshness"] == "stale"
