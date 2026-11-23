"""Pruebas del Execution Ledger (Fase 3). SQLite temporal, reloj inyectado; sin red."""
import json
import os
import sqlite3
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from execution_ledger import Ledger, LedgerError, request_hash
from shared import db

ROOT = Path(__file__).resolve().parents[2]
SCOPE = "project:p1"


class Clock:
    def __init__(self):
        self.t = 1_700_000_000_000

    def __call__(self):
        return self.t

    def advance(self, seconds):
        self.t += int(seconds * 1000)


@pytest.fixture
def base(tmp_path):
    path = tmp_path / "context.db"
    db.init(path)
    return path


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def lg(base, clock):
    return Ledger(base, clock)


def reserve(lg, key="k1", op_class="safe", request=None, **kw):
    return lg.reserve(SCOPE, key, "deploy.test", op_class, request=request or {"a": 1}, **kw)


def events(lg, op_id):
    return [(e["type"], e["from_state"], e["to_state"], e["actor"])
            for e in lg.get(SCOPE, operation_id=op_id)["events"]]


# --------------------------------------------------------------------------- #
# Reserva y decisiones
# --------------------------------------------------------------------------- #
def test_reserva_nueva(lg, clock):
    r = reserve(lg, lease_seconds=60)
    assert r["decision"] == "reserved"
    assert r["fencing_token"] == 1 and r["attempt_no"] == 1
    assert r["lease_expires_at"] == clock.t + 60_000
    assert events(lg, r["operation_id"]) == [("reserved", None, "reserved", "client")]


def test_misma_clave_en_curso(lg):
    a = reserve(lg)
    b = reserve(lg)
    assert b["decision"] == "in_progress" and b["operation_id"] == a["operation_id"]
    assert "fencing_token" not in b


@pytest.mark.parametrize("cambio", [
    {"request": {"a": 2}}, {"op_class": "verifiable"}, {"operation_type": "otro.tipo"}])
def test_conflicto_con_otro_request_tipo_o_clase(lg, cambio):
    reserve(lg)
    args = {"request": {"a": 1}, "op_class": "safe", "operation_type": "deploy.test", **cambio}
    r = lg.reserve(SCOPE, "k1", args["operation_type"], args["op_class"], request=args["request"])
    assert r["decision"] == "conflict"


def test_hash_independiente_del_orden_de_claves():
    assert request_hash({"a": 1, "b": [1, 2]}) == request_hash({"b": [1, 2], "a": 1})
    assert request_hash({"a": 1}) != request_hash({"a": 2})


def test_scopes_independientes(lg):
    reserve(lg)
    r = lg.reserve("project:p2", "k1", "deploy.test", "safe", request={"a": 1})
    assert r["decision"] == "reserved"


def test_ciclo_completo_y_ya_hecha(lg):
    r = reserve(lg)
    assert lg.start(SCOPE, r["attempt_id"], 1)["state"] == "running"
    out = lg.complete(SCOPE, r["attempt_id"], 1, "succeeded", result={"filas": 3})
    assert out == {"status": "ok", "operation_id": r["operation_id"], "state": "succeeded", "late": False}
    again = reserve(lg)
    assert again["decision"] == "already_succeeded"
    assert json.loads(again["result"]) == {"filas": 3}
    assert events(lg, r["operation_id"]) == [
        ("reserved", None, "reserved", "client"), ("started", "reserved", "running", "client"),
        ("completed", "running", "succeeded", "client")]


@pytest.mark.parametrize("op_class,decision", [
    ("safe", "reserved"), ("verifiable", "reserved"), ("non_idempotent", "needs_reconciliation")])
def test_tras_fallo(lg, op_class, decision):
    r = reserve(lg, op_class=op_class)
    lg.complete(SCOPE, r["attempt_id"], 1, "failed", error="timeout")
    again = reserve(lg, op_class=op_class)
    assert again["decision"] == decision
    if decision == "reserved":
        assert again["attempt_no"] == 2 and again["fencing_token"] == 2


# --------------------------------------------------------------------------- #
# Leases, expiración y fencing
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("op_class,esperado", [
    ("safe", "abandoned"), ("verifiable", "unknown"), ("non_idempotent", "unknown")])
@pytest.mark.parametrize("iniciado", [False, True])
def test_expiracion_por_clase(lg, clock, op_class, esperado, iniciado):
    r = reserve(lg, op_class=op_class, lease_seconds=30)
    if iniciado:
        lg.start(SCOPE, r["attempt_id"], 1)
    clock.advance(31)
    assert lg.expire() == 1
    op = lg.get(SCOPE, operation_id=r["operation_id"])
    assert op["state"] == esperado and op["attempts"][0]["state"] == esperado
    assert events(lg, r["operation_id"])[-1] == (
        "lease_expired", "running" if iniciado else "reserved", esperado, "system")


def test_expiracion_perezosa_al_reservar(lg, clock):
    reserve(lg, lease_seconds=10)
    clock.advance(11)
    r = reserve(lg)
    assert r["decision"] == "reserved" and r["attempt_no"] == 2


def test_heartbeat_extiende_el_lease(lg, clock):
    r = reserve(lg, lease_seconds=30)
    lg.start(SCOPE, r["attempt_id"], 1)
    for _ in range(5):
        clock.advance(20)
        lg.heartbeat(SCOPE, r["attempt_id"], 1, lease_seconds=30)
    assert lg.expire() == 0
    assert reserve(lg)["decision"] == "in_progress"


def test_token_obsoleto_no_cambia_nada(lg, clock):
    r1 = reserve(lg, lease_seconds=10)
    clock.advance(11)
    r2 = reserve(lg)
    assert r2["fencing_token"] == 2
    for call in (lambda: lg.start(SCOPE, r1["attempt_id"], 1),
                 lambda: lg.heartbeat(SCOPE, r1["attempt_id"], 1),
                 lambda: lg.complete(SCOPE, r1["attempt_id"], 1, "succeeded"),
                 lambda: lg.complete(SCOPE, r2["attempt_id"], 1, "succeeded")):
        with pytest.raises(LedgerError) as exc:
            call()
        assert exc.value.code == "stale_attempt"
    op = lg.get(SCOPE, operation_id=r2["operation_id"])
    assert op["state"] == "reserved" and op["current_attempt"] == r2["attempt_id"]


def test_cierre_tardio_del_intento_vigente(lg, clock):
    r = reserve(lg, op_class="verifiable", lease_seconds=10)
    lg.start(SCOPE, r["attempt_id"], 1)
    clock.advance(11)
    lg.expire()
    out = lg.complete(SCOPE, r["attempt_id"], 1, "succeeded")
    assert out["late"] is True and out["state"] == "succeeded"
    assert events(lg, r["operation_id"])[-1] == ("late_completed", "unknown", "succeeded", "client")


def test_heartbeat_tras_expirar_es_obsoleto(lg, clock):
    r = reserve(lg, op_class="verifiable", lease_seconds=10)
    clock.advance(11)
    with pytest.raises(LedgerError) as exc:
        lg.heartbeat(SCOPE, r["attempt_id"], 1)
    assert exc.value.code == "stale_attempt"


def test_start_es_idempotente_y_no_reabre(lg):
    r = reserve(lg)
    lg.start(SCOPE, r["attempt_id"], 1)
    assert lg.start(SCOPE, r["attempt_id"], 1)["state"] == "running"
    lg.complete(SCOPE, r["attempt_id"], 1, "succeeded")
    with pytest.raises(LedgerError):
        lg.start(SCOPE, r["attempt_id"], 1)
    with pytest.raises(LedgerError):
        lg.complete(SCOPE, r["attempt_id"], 1, "failed")


def test_otro_scope_no_ve_ni_toca(lg):
    r = reserve(lg)
    assert lg.get("project:p2", operation_id=r["operation_id"]) is None
    with pytest.raises(LedgerError) as exc:
        lg.start("project:p2", r["attempt_id"], 1)
    assert exc.value.code == "not_found"


# --------------------------------------------------------------------------- #
# Reconciliación
# --------------------------------------------------------------------------- #
def _unknown(lg, clock, op_class, key="k1"):
    r = reserve(lg, key=key, op_class=op_class, lease_seconds=10)
    clock.advance(11)
    lg.expire()
    return r


def test_verifiable_desconocida_la_resuelve_el_cliente(lg, clock):
    r = _unknown(lg, clock, "verifiable")
    assert reserve(lg, op_class="verifiable")["decision"] == "needs_reconciliation"
    out = lg.resolve(r["operation_id"], "succeeded", "el archivo existe con el hash esperado", scope=SCOPE)
    assert out["state"] == "succeeded"
    assert reserve(lg, op_class="verifiable")["decision"] == "already_succeeded"
    assert events(lg, r["operation_id"])[-1] == ("resolved", "unknown", "succeeded", "client")


def test_non_idempotent_solo_la_resuelve_una_persona(lg, clock):
    r = _unknown(lg, clock, "non_idempotent")
    with pytest.raises(LedgerError) as exc:
        lg.resolve(r["operation_id"], "succeeded", "creo que salió bien", scope=SCOPE)
    assert exc.value.code == "not_allowed"
    with pytest.raises(LedgerError):
        lg.resolve(r["operation_id"], "abandoned", "x", actor="client", scope=SCOPE)
    lg.resolve(r["operation_id"], "abandoned", "verificado en el sistema destino: no se ejecutó",
               actor="human")
    again = reserve(lg, op_class="non_idempotent")
    assert again["decision"] == "reserved" and again["attempt_no"] == 2


def test_persona_resuelve_un_fallo_non_idempotent(lg):
    r = reserve(lg, op_class="non_idempotent")
    lg.complete(SCOPE, r["attempt_id"], 1, "failed", error="500")
    lg.resolve(r["operation_id"], "abandoned", "reintento autorizado", actor="human")
    op = lg.get(SCOPE, operation_id=r["operation_id"])
    assert op["state"] == "abandoned" and op["attempts"][0]["state"] == "failed"
    assert reserve(lg, op_class="non_idempotent")["decision"] == "reserved"


def test_resolver_exige_nota_y_estado_pendiente(lg):
    r = reserve(lg)
    with pytest.raises(LedgerError):
        lg.resolve(r["operation_id"], "succeeded", "  ", actor="human")
    with pytest.raises(LedgerError) as exc:
        lg.resolve(r["operation_id"], "succeeded", "nota", actor="human")
    assert exc.value.code == "not_allowed"


# --------------------------------------------------------------------------- #
# Validación, redacción, historial y persistencia
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("kwargs", [
    {"idempotency_key": ""}, {"idempotency_key": "x" * 201}, {"operation_type": "Con Espacios"},
    {"op_class": "otra"}, {"lease_seconds": 5}, {"lease_seconds": 3601}, {"lease_seconds": True},
    {"request": {"x": "a" * 70_000}}, {"request": {"x": object()}}])
def test_argumentos_invalidos(lg, kwargs):
    args = {"idempotency_key": "k", "operation_type": "t", "op_class": "safe", "request": None, **kwargs}
    with pytest.raises(LedgerError) as exc:
        lg.reserve(SCOPE, args.pop("idempotency_key"), args.pop("operation_type"), args.pop("op_class"), **args)
    assert exc.value.code == "invalid_argument"


def test_texto_libre_redactado_y_limitado(lg):
    r = reserve(lg, summary="deploy con password=hunter2", op_class="verifiable")
    lg.complete(SCOPE, r["attempt_id"], 1, "failed",
                result="Authorization: Bearer abcdefghijklmnop " + "x" * 9000,
                error="postgres://app:s3cr3t@db:5432/x")
    op = lg.get(SCOPE, operation_id=r["operation_id"])
    assert "hunter2" not in op["summary"] and "[REDACTADO]" in op["summary"]
    assert "abcdefghijklmnop" not in op["result"] and op["result"].endswith("[truncado]")
    assert "s3cr3t" not in op["attempts"][0]["error"]


def test_historial_filtros_paginacion_y_atencion(lg, clock):
    for i in range(5):
        r = reserve(lg, key=f"k{i}")
        lg.complete(SCOPE, r["attempt_id"], 1, "succeeded")
        clock.advance(1)
    _unknown(lg, clock, "non_idempotent", key="pendiente")
    assert len(lg.history(SCOPE)) == 6
    assert [o["idempotency_key"] for o in lg.history(SCOPE, limit=2, offset=1)] == ["k4", "k3"]
    assert {o["state"] for o in lg.history(SCOPE, state="succeeded")} == {"succeeded"}
    assert [o["state"] for o in lg.history(None, attention=True)] == ["unknown"]
    assert lg.attention_count() == 1
    assert lg.history("project:otro") == []


def test_eventos_solo_anexar(lg, base):
    reserve(lg)
    conn = sqlite3.connect(base)
    try:
        for sql in ("UPDATE event SET actor = 'human'", "DELETE FROM event"):
            with pytest.raises(sqlite3.DatabaseError, match="solo anexar"):
                conn.execute(sql)
    finally:
        conn.close()


def test_el_historial_sobrevive_a_reabrir(base, clock):
    r = reserve(Ledger(base, clock), lease_seconds=10)
    clock.advance(11)
    nuevo = Ledger(base, clock)
    assert nuevo.expire() == 1
    assert nuevo.get(SCOPE, idempotency_key="k1")["state"] == "abandoned"
    assert nuevo.get(SCOPE, operation_id=r["operation_id"])["attempts"][0]["state"] == "abandoned"


# --------------------------------------------------------------------------- #
# Concurrencia
# --------------------------------------------------------------------------- #
def test_misma_clave_concurrente_se_reserva_una_vez(base):
    code = ("import json, sys\nsys.path.insert(0, sys.argv[2])\nfrom execution_ledger import Ledger\n"
            "r = Ledger(sys.argv[1]).reserve('project:p1', 'carrera', 'deploy.test', 'non_idempotent', "
            "request={'a': 1})\nprint(r['decision'])\n")
    procs = [subprocess.Popen([sys.executable, "-c", code, str(base), str(ROOT)], cwd=ROOT,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
             for _ in range(2)]
    barrier = threading.Barrier(8)
    decisions, errors = [], []

    def worker():
        try:
            barrier.wait()
            decisions.append(Ledger(base).reserve(SCOPE, "carrera", "deploy.test", "non_idempotent",
                                                  request={"a": 1})["decision"])
        except Exception as exc:  # noqa: BLE001
            errors.append(repr(exc))

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    for p in procs:
        out, err = p.communicate(timeout=120)
        assert p.returncode == 0, err
        decisions.append(out.strip())
    assert errors == []
    assert sorted(decisions) == ["in_progress"] * 9 + ["reserved"]


# --------------------------------------------------------------------------- #
# CLI de operación
# --------------------------------------------------------------------------- #
def _cli(base, *args):
    env = {**os.environ, "REPO_CONTEXT_DB_PATH": str(base)}
    r = subprocess.run([sys.executable, "-m", "execution_ledger", *args], cwd=ROOT, env=env,
                       capture_output=True, text=True, timeout=120)
    return r.returncode, json.loads(r.stdout)


def test_cli_listar_ver_y_resolver(base, clock):
    lg = Ledger(base, clock)
    r = _unknown(lg, clock, "non_idempotent")
    code, out = _cli(base, "attention")
    assert code == 0 and out == {"attention": 1}
    code, out = _cli(base, "list")
    assert code == 0 and [o["id"] for o in out] == [r["operation_id"]]
    code, out = _cli(base, "show", r["operation_id"])
    assert code == 0 and out["state"] == "unknown" and len(out["attempts"]) == 1
    code, out = _cli(base, "resolve", r["operation_id"], "--as", "succeeded", "--note", "confirmado en destino")
    assert code == 0 and out["state"] == "succeeded"
    assert lg.get(None, operation_id=r["operation_id"])["events"][-1]["actor"] == "human"
    code, out = _cli(base, "list")
    assert code == 0 and out == []
    code, out = _cli(base, "show", "op_no_existe")
    assert code == 1 and out["code"] == "not_found"
