"""Graph Engine (Fase 6): extractores, construcción, consultas y proyección; sin Valkey real."""
import fnmatch
import json
from pathlib import Path

import pytest

from graph_engine import GraphEngine, GraphError
from graph_engine.build import GraphBuilder, type_id
from graph_engine.extract import FileFacts, extract, extract_csharp, extract_graphql, extract_typescript
from repo_context import graph_source, mcp_server
from repo_context.server import common, engines
from shared import config as shared_config
from shared import db

CMD = """using MediatR;
namespace Ops.Application.Commands;

/// <summary>class Falsa : Nada</summary>
public sealed record CrearAfiliadoCommand(string Cedula) : ICommand<Result>;
"""
HANDLER = """using Ops.Application.Commands;
using Ops.Domain;
namespace Ops.Application.Handlers;

[Authorize]
internal sealed class CrearAfiliadoCommandHandler(
    IAfiliadoRepository repo)
    : ICommandHandler<CrearAfiliadoCommand>, IDisposable
{
    // new Fantasma() no cuenta
    private const string Texto = "Afiliado";
    public Task<Result> Handle(CrearAfiliadoCommand c, CancellationToken ct) => repo.Add(new Afiliado(c.Cedula));
}
"""
DOMAIN = """namespace Ops.Domain;
public interface IAfiliadoRepository : IRepository<Afiliado> { }
public class Afiliado : Entity { }
public enum Estado { Activo, Inactivo }
"""
OTHER_DOMAIN = """namespace Otro.Domain;
public class Afiliado { }
"""
SHARED = """namespace Ops.Domain;
public interface IRepository<T> { }
public abstract class Entity { }
"""
MUTATION = """using Ops.Application.Commands;
namespace Ops.Api;
public class AfiliadoMutation
{
    public Task Crear(ISender sender) => sender.Send(new CrearAfiliadoCommand("1"));
}
"""
TESTS = """using Ops.Application.Handlers;
namespace Ops.Tests;
public class CrearAfiliadoCommandHandlerTests
{
    public void Prueba() { var h = typeof(CrearAfiliadoCommandHandler); }
}
"""

FILES = {
    "src/App/CrearAfiliadoCommand.cs": CMD,
    "src/App/CrearAfiliadoCommandHandler.cs": HANDLER,
    "src/Domain/Afiliado.cs": DOMAIN,
    "src/Otro/Afiliado.cs": OTHER_DOMAIN,
    "src/Domain/Shared.cs": SHARED,
    "src/Api/AfiliadoMutation.cs": MUTATION,
    "tests/CrearAfiliadoCommandHandlerTests.cs": TESTS,
}


def _graph(files=FILES):
    facts = [extract(p, t, p.startswith("tests/")) for p, t in files.items()]
    nodes, edges = GraphBuilder([f for f in facts if f], {p: "s" * 64 for p in files}).build()
    return {n.id: n for n in nodes}, {(e.src, e.dst, e.type): e for e in edges}


def T(fq):
    return type_id("csharp", fq)


# --------------------------------------------------------------------------- #
# Extractores
# --------------------------------------------------------------------------- #
def test_csharp_handler_record_y_comentarios():
    f = extract_csharp("h.cs", HANDLER)
    assert f.namespaces == ["Ops.Application.Handlers"]
    assert f.usings == ["Ops.Application.Commands", "Ops.Domain"]
    (h,) = f.types
    assert (h.name, h.kind, h.line) == ("CrearAfiliadoCommandHandler", "class", 6)
    assert [b for b, _ in h.bases] == ["ICommandHandler", "IDisposable"]
    assert h.handles == [("CrearAfiliadoCommand", 8)]
    assert "Afiliado" in h.uses and "Fantasma" not in h.uses
    r = extract_csharp("c.cs", CMD).types
    assert [(t.name, t.kind, [b for b, _ in t.bases]) for t in r] == [("CrearAfiliadoCommand", "record", ["ICommand"])]


def test_csharp_enum_sin_bases_e_interfaz_generica():
    f = extract_csharp("d.cs", DOMAIN)
    kinds = {t.name: (t.kind, [b for b, _ in t.bases]) for t in f.types}
    assert kinds == {"IAfiliadoRepository": ("interface", ["IRepository"]), "Afiliado": ("class", ["Entity"]),
                     "Estado": ("enum", [])}


def test_typescript_imports_clases_y_gql():
    src = """import { Api, type Tipo as T2 } from './api';
import Default from "../lib/default";
import 'polyfills';
const Q = gql`
  query Afiliados($id: ID) { getAfiliados(id: $id) { id } alias: otroCampo { x } }
`;
export class Servicio extends Base implements IServicio, Otro {
  constructor(private api: Api) {}
}
"""
    f = extract_typescript("src/app/servicio.ts", src)
    assert [(m, n) for m, n, _ in f.imports] == [("./api", ["Api", "T2"]), ("../lib/default", ["Default"]),
                                                  ("polyfills", [])]
    (c,) = f.types
    assert [b for b, _ in c.bases] == ["Base", "IServicio", "Otro"] and "Api" in c.uses
    assert f.operations[0][0] == "query" and f.operations[0][1] == ["getAfiliados", "otroCampo"]


def test_graphql_tipos_raiz_y_union():
    src = """# comentario: type Falso
type Query {
  getAfiliados(id: ID!): [Afiliado!]!
}
type Afiliado implements Nodo & Persona { id: ID!  estado: Estado }
union Resultado = Afiliado | Error
"""
    f = extract_graphql("schema.graphql", src)
    names = {t.name: t for t in f.types}
    assert set(names) == {"Query", "Afiliado", "Resultado"}
    assert list(names["Query"].uses) == ["Afiliado"] and list(names["Afiliado"].uses) == ["Estado"]
    assert [b for b, _ in names["Afiliado"].bases] == ["Nodo", "Persona"]
    assert set(names["Resultado"].uses) == {"Afiliado", "Error"}
    assert f.root_fields == [("Query", "getAfiliados", 3)]


def test_extract_ignora_otros_lenguajes():
    assert extract("README.md", "# x") is None


@pytest.mark.parametrize("path,lang", [
    ("A.cs", "csharp"), ("A.CS", "csharp"), ("a.tsx", "typescript"), ("a.mjs", "typescript"),
    ("a.d.ts", "typescript"), ("q.graphql", "graphql"), ("q.gql", "graphql"),
])
def test_extract_despacha_por_extension(path, lang):
    assert extract(path, "").lang == lang


@pytest.mark.parametrize("path", ["Makefile", "a.csx", "a.cs.bak", "dir.cs/archivo"])
def test_extract_sin_extractor_devuelve_none(path):
    assert extract(path, "") is None


# --------------------------------------------------------------------------- #
# Construcción y resolución
# --------------------------------------------------------------------------- #
def test_aristas_y_confianza():
    nodes, edges = _graph()
    h, cmd = T("Ops.Application.Handlers.CrearAfiliadoCommandHandler"), T("Ops.Application.Commands.CrearAfiliadoCommand")
    assert edges[(h, cmd, "handles")].confidence == "high"
    assert edges[(h, cmd, "handles")].line == 8 and edges[(h, cmd, "handles")].sha256 == "s" * 64
    # 'Afiliado' existe en dos namespaces: el using del handler lo resuelve a Ops.Domain.
    assert edges[(h, T("Ops.Domain.Afiliado"), "uses")].confidence == "high"
    assert (h, T("Otro.Domain.Afiliado"), "uses") not in edges
    assert edges[(T("Ops.Domain.Afiliado"), T("Ops.Domain.Entity"), "inherits")].confidence == "high"
    assert (T("Ops.Domain.IAfiliadoRepository"), T("Ops.Domain.IRepository"), "inherits") in edges
    assert (h, T("Ops.Domain.IAfiliadoRepository"), "uses") in edges
    mut = T("Ops.Api.AfiliadoMutation")
    assert (mut, cmd, "uses") in edges
    tst = T("Ops.Tests.CrearAfiliadoCommandHandlerTests")
    assert edges[(tst, h, "tests")].confidence == "high"
    assert ("file:src/App/CrearAfiliadoCommandHandler.cs", h, "declares") in edges


def test_nombre_ambiguo_sin_using_es_low():
    files = {"a/X.cs": "namespace A; public class X {}", "b/X.cs": "namespace B; public class X {}",
             "c/Y.cs": "namespace C; public class Y { X campo; }"}
    _, edges = _graph(files)
    lows = [e for e in edges.values() if e.type == "uses"]
    assert {e.dst for e in lows} == {T("A.X"), T("B.X")} and all(e.confidence == "low" for e in lows)


def test_partial_un_solo_nodo():
    nodes, _ = _graph({"a.cs": "namespace N; public partial class P {}", "b.cs": "namespace N; public partial class P {}"})
    assert [n for n in nodes if n.startswith("type:")] == [T("N.P")]


def test_typescript_resuelve_imports_relativos_y_graphql_a_csharp():
    files = {
        "web/src/api.ts": "export class Api {}\n",
        "web/src/servicio.ts": ("import { Api } from './api';\nconst Q = gql`query { getAfiliados { id } }`;\n"
                                "export class Servicio { constructor(private api: Api) {} }\n"),
        "src/GetAfiliadosQuery.cs": "namespace N; public record GetAfiliadosQuery();",
    }
    _, edges = _graph(files)
    ts = lambda p, n: type_id("typescript", f"{p}#{n}")  # noqa: E731
    assert ("file:web/src/servicio.ts", "file:web/src/api.ts", "imports") in edges
    assert (ts("web/src/servicio.ts", "Servicio"), ts("web/src/api.ts", "Api"), "uses") in edges
    res = edges[("file:web/src/servicio.ts", T("N.GetAfiliadosQuery"), "resolves")]
    assert res.confidence == "low"


# --------------------------------------------------------------------------- #
# Motor: construcción bajo demanda, impacto, vecinos, proyección
# --------------------------------------------------------------------------- #
class FakeSource:
    def __init__(self, files=FILES):
        self.version, self.calls = "1", 0
        self.files_map = dict(files)

    def index_version(self, project):
        return self.version

    def files(self, project):
        self.calls += 1
        return [{"path": p, "sha256": "s" * 64, "text": t, "is_test": p.startswith("tests/")}
                for p, t in self.files_map.items()]


class FakeProjection:
    def __init__(self, fail=False):
        self.data, self.fail = {}, fail

    def publish(self, project, build_id, incoming):
        self.data = {"build": build_id, "in": incoming}

    def drop(self, project):
        self.dropped = getattr(self, "dropped", []) + [project]
        self.data = {}

    def incoming(self, project, build_id, ids):
        if self.fail:
            raise ConnectionError("valkey caido")
        if self.data.get("build") != build_id:
            return None
        return {i: self.data["in"].get(i, []) for i in ids}


@pytest.fixture
def engine(tmp_path):
    path = tmp_path / "context.db"
    db.init(path)
    return GraphEngine(path, FakeSource(), FakeProjection())


def test_construccion_bajo_demanda_y_reconstruccion(engine):
    assert engine.status("p1")["built"] is False
    b1 = engine.ensure_built("p1")
    assert b1["nodes"] > 0 and b1["index_version"] == "1" and engine.source.calls == 1
    engine.ensure_built("p1")
    assert engine.source.calls == 1
    engine.source.version = "2"
    assert engine.status("p1")["stale"] is True
    b2 = engine.ensure_built("p1")
    assert engine.source.calls == 2 and b2["build_id"] != b1["build_id"]
    assert engine.status("p1")["stale"] is False


def test_impacto_de_un_comando(engine):
    out = engine.impact("p1", "CrearAfiliadoCommand", depth=2)
    assert out["source"] == "valkey"
    by = {d["name"]: d for d in out["dependents"]}
    assert by["CrearAfiliadoCommandHandler"]["via"]["type"] == "handles"
    assert by["CrearAfiliadoCommandHandler"]["distance"] == 1
    assert by["CrearAfiliadoCommandHandler"]["via"]["path"] == "src/App/CrearAfiliadoCommandHandler.cs"
    assert by["AfiliadoMutation"]["via"]["type"] == "uses"
    assert by["CrearAfiliadoCommandHandlerTests"]["distance"] == 2


def test_impacto_prefiere_la_arista_mas_especifica(engine):
    # El handler llega al comando por 'handles' y por 'uses': debe mostrarse 'handles'
    # aunque la proyección devuelva primero 'uses'.
    engine.ensure_built("p1")
    data = engine.projection.data["in"]
    for node, members in data.items():
        data[node] = sorted(members, key=lambda m: '"handles"' in m)
    out = engine.impact("p1", "CrearAfiliadoCommand", depth=1)
    by = {d["name"]: d["via"]["type"] for d in out["dependents"]}
    assert by["CrearAfiliadoCommandHandler"] == "handles"


def test_impacto_por_ruta_profundidad_y_filtros(engine):
    out = engine.impact("p1", "src/Domain/Shared.cs", depth=1)
    assert {t["name"] for t in out["targets"]} >= {"IRepository", "Entity", "Shared.cs"}
    assert {d["name"] for d in out["dependents"]} == {"Afiliado", "IAfiliadoRepository"}
    only = engine.impact("p1", "CrearAfiliadoCommand", depth=3, edge_types=["handles"])
    assert [d["name"] for d in only["dependents"]] == ["CrearAfiliadoCommandHandler"]
    assert engine.impact("p1", "NoExiste")["dependents"] == []
    with pytest.raises(GraphError):
        engine.impact("p1", "X", edge_types=["inventada"])
    assert len(engine.impact("p1", "Afiliado", depth=4, limit=1)["dependents"]) == 1


def test_impacto_cae_a_sqlite_si_falla_la_proyeccion(tmp_path):
    path = tmp_path / "context.db"
    db.init(path)
    for proj in (FakeProjection(fail=True), None):
        eng = GraphEngine(path, FakeSource(), proj)
        out = eng.impact("p1", "CrearAfiliadoCommand")
        assert out["source"] == "sqlite" and out["dependents"]


def test_vecinos(engine):
    out = engine.neighbors("p1", "CrearAfiliadoCommandHandler", direction="out", edge_types=["handles", "uses"])
    assert {(o["name"], o["type"]) for o in out["outgoing"]} >= {("CrearAfiliadoCommand", "handles"),
                                                                  ("Afiliado", "uses")}
    assert out["incoming"] == []
    both = engine.neighbors("p1", "CrearAfiliadoCommandHandler")
    assert any(i["type"] == "tests" for i in both["incoming"])
    with pytest.raises(GraphError):
        engine.neighbors("p1", "X", direction="arriba")


def test_uso_y_limpieza_de_grafos(engine):
    t = [1_000_000_000]
    engine.clock = lambda: t[0]
    engine.ensure_built("p1")
    engine.ensure_built("p2")
    assert {b["project"]: b["last_used_at"] for b in engine.stats()} == {"p1": t[0], "p2": t[0]}
    t[0] += 10 * 86_400_000
    engine.impact("p2", "CrearAfiliadoCommand")              # p2 se usa; p1 no
    t[0] += 25 * 86_400_000                                  # p1 lleva 35 días sin uso
    assert engine.prune({"p1", "p2"}, max_age_days=30) == ["p1"]
    assert [b["project"] for b in engine.stats()] == ["p2"]
    assert engine.projection.dropped == ["p1"]
    assert engine.prune({"p1"}, max_age_days=30) == ["p2"]   # p2 ya no está en el registro
    assert engine.stats() == []


# --------------------------------------------------------------------------- #
# Adaptadores de Valkey
# --------------------------------------------------------------------------- #
def test_reconstruccion_del_texto_desde_fragmentos():
    parts = [{"start_line": 1, "text": "namespace N;"}, {"start_line": 3, "text": "public class A\n{\n}"}]
    assert graph_source._rebuild(parts) == "namespace N;\n\npublic class A\n{\n}"
    f = extract_csharp("a.cs", graph_source._rebuild(parts))
    assert f.types[0].line == 3


class FakeRedis:
    def __init__(self):
        self.sets, self.kv = {}, {}

    def pipeline(self, transaction=False):
        return FakePipe(self)

    def sadd(self, key, *members):
        self.sets.setdefault(key, set()).update(members)

    def smembers(self, key):
        return set(self.sets.get(key, set()))

    def set(self, key, value, ex=None):
        self.kv[key] = value

    def get(self, key):
        return self.kv.get(key)

    def mget(self, keys):
        return [self.kv.get(k) for k in keys]

    def scan_iter(self, match, count=None):
        return [k for k in list(self.sets) + list(self.kv) if fnmatch.fnmatchcase(k, match)]

    def delete(self, *keys):
        for k in keys:
            self.sets.pop(k, None)
            self.kv.pop(k, None)


class FakePipe:
    def __init__(self, r):
        self.r, self.ops = r, []

    def __getattr__(self, name):
        return lambda *a, **kw: self.ops.append((name, a, kw))

    def execute(self):
        return [getattr(self.r, n)(*a, **kw) for n, a, kw in self.ops]


def test_proyeccion_publica_lee_y_borra_builds_viejos():
    proj = graph_source.ValkeyGraphProjection(client=FakeRedis())
    proj.publish("p1", "b1", {"type:x": ["m1", "m2"]})
    got = proj.incoming("p1", "b1", ["type:x", "type:y"])
    assert sorted(got["type:x"]) == ["m1", "m2"] and got["type:y"] == []
    proj.publish("p1", "b2", {"type:z": ["m3"]})
    assert proj.incoming("p1", "b1", ["type:x"]) is None
    keys = set(proj._client.sets)
    assert keys == {"repoctx:graph:v1:p1:b2:in:type:z"}
    assert proj._client.kv == {"repoctx:graph:v1:p1:current": "b2"}
    proj.publish("p2", "c1", {"type:w": ["m4"]})
    proj.drop("p1")
    assert set(proj._client.sets) == {"repoctx:graph:v1:p2:c1:in:type:w"}
    assert proj._client.kv == {"repoctx:graph:v1:p2:current": "c1"}


# --------------------------------------------------------------------------- #
# Caché de hechos de extracción
# --------------------------------------------------------------------------- #
TS_SAMPLE = ("import { Api, type Otro as O } from './api';\n"
             "export class Servicio extends Base implements IServicio { constructor(private api: Api) {} }\n"
             "const q = gql`query Afiliados { afiliados { id } }`;\n")
GQL_SAMPLE = "type Query {\n  afiliados(first: Int): [Afiliado]\n}\ntype Afiliado implements Nodo { id: ID }\nunion R = A | B\n"


@pytest.mark.parametrize("path,text", [
    ("src/App/CrearAfiliadoCommandHandler.cs", HANDLER), ("src/Domain/Afiliado.cs", DOMAIN),
    ("web/servicio.ts", TS_SAMPLE), ("api/schema.graphql", GQL_SAMPLE)])
def test_hechos_sobreviven_a_json(path, text):
    facts = extract(path, text)
    assert FileFacts.from_dict(json.loads(json.dumps(facts.to_dict()))) == facts


class ShaSource(FakeSource):
    def __init__(self):
        super().__init__()
        self.shas = {}

    def files(self, project):
        return [{**f, "sha256": self.shas.get(f["path"], "s" * 64)} for f in super().files(project)]


@pytest.fixture
def cached_engine(tmp_path, monkeypatch):
    path = tmp_path / "context.db"
    db.init(path)
    calls = []

    def counting_extract(p, text, is_test=False):
        calls.append(p)
        return extract(p, text, is_test)

    monkeypatch.setattr("graph_engine.engine.extract", counting_extract)
    cache = graph_source.ValkeyFactsCache(client=FakeRedis())
    eng = GraphEngine(path, ShaSource(), FakeProjection(), facts_cache=cache)
    eng.extract_calls = calls
    return eng


def test_reconstruccion_reutiliza_hechos_de_archivos_sin_cambios(cached_engine):
    eng = cached_engine
    b1 = eng.build("p1")
    assert len(eng.extract_calls) == len(FILES)
    eng.extract_calls.clear()
    b2 = eng.build("p1")
    assert eng.extract_calls == []
    assert (b2["files"], b2["nodes"], b2["edges"]) == (b1["files"], b1["nodes"], b1["edges"])
    eng.source.shas["src/Domain/Afiliado.cs"] = "n" * 64                  # cambia un solo archivo
    eng.build("p1")
    assert eng.extract_calls == ["src/Domain/Afiliado.cs"]


def test_grafo_con_cache_es_igual_al_grafo_sin_cache(cached_engine, tmp_path):
    cached_engine.build("p1")
    from_cache = cached_engine.build("p1")
    plain_path = tmp_path / "plain.db"
    db.init(plain_path)
    plain = GraphEngine(plain_path, FakeSource(), FakeProjection()).build("p1")
    assert (from_cache["files"], from_cache["nodes"], from_cache["edges"]) == \
        (plain["files"], plain["nodes"], plain["edges"])


def test_cache_ignora_entradas_de_otro_sha_test_o_corruptas(cached_engine):
    eng = cached_engine
    eng.build("p1")
    client = eng.facts_cache._client
    victim = next(iter(client.kv))
    client.kv[victim] = "no es json"
    eng.extract_calls.clear()
    eng.build("p1")
    assert len(eng.extract_calls) == 1


def test_build_funciona_si_la_cache_falla(cached_engine, monkeypatch):
    def boom(*a, **k):
        raise ConnectionError("valkey caido")

    monkeypatch.setattr(cached_engine.facts_cache, "get_many", boom)
    monkeypatch.setattr(cached_engine.facts_cache, "put_many", boom)
    assert cached_engine.build("p1")["nodes"] > 0


def test_cache_no_choca_con_la_proyeccion_y_se_borra_aparte(cached_engine):
    eng, client = cached_engine, cached_engine.facts_cache._client
    eng.build("p1")
    proj = graph_source.ValkeyGraphProjection(client=client)
    proj.publish("p1", "b1", {"type:x": ["m"]})
    proj.publish("p1", "b2", {"type:y": ["m"]})             # barre los builds viejos de la proyección
    facts_keys = {k for k in client.kv if ":_facts:" in k}
    assert len(facts_keys) == len(FILES)
    proj.drop("p1")
    assert {k for k in client.kv if ":_facts:" in k} == facts_keys
    eng.facts_cache.drop("p1")
    assert not {k for k in client.kv if ":_facts:" in k}


def test_estado_en_una_llamada(engine, tmp_path, monkeypatch):
    from memory_engine import MemoryEngine
    monkeypatch.setattr(shared_config, "DB_PATH", str(engine.path))
    monkeypatch.setattr(engines, "_GRAPH", engine)
    monkeypatch.setattr(engines, "_MEMORY", MemoryEngine(engine.path, pubkey_path=tmp_path / "no.json"))
    monkeypatch.setattr(engines, "_INVALIDATION", None)
    monkeypatch.setattr(engines, "_LEDGER", None)
    monkeypatch.setattr(common, "active_project",
                        lambda ws=None: (Path("C:/REPOSITORIOS/p1"), {"status": "active", "project": {"id": "p1"}}))
    mcp_server.memory_propose_tool("Regla", "Cuerpo", "fact")
    out = mcp_server.ai_context_status_tool()
    assert out["status"] == "ok" and out["proposals_pending"] == 1 and out["stale_memories"] == 0
    assert out["ledger_attention"] == 0
    assert out["recent_24h"] == {"hours": 24, "approved": 0, "rejected": 0, "revoked": 0}
    assert out["graph"]["built"] is False


# --------------------------------------------------------------------------- #
# Tools MCP
# --------------------------------------------------------------------------- #
def test_tools_mcp(engine, monkeypatch):
    monkeypatch.setattr(shared_config, "DB_PATH", str(engine.path))
    monkeypatch.setattr(engines, "_GRAPH", engine)
    monkeypatch.setattr(common, "active_project",
                        lambda ws=None: (Path("C:/REPOSITORIOS/p1"), {"status": "active", "project": {"id": "p1"}}))
    out = mcp_server.graph_impact_tool("CrearAfiliadoCommand")
    assert out["status"] == "ok" and "aproximado" in out["notice"] and out["dependents"]
    assert mcp_server.graph_impact_tool("X", edge_types="handles")["status"] == "invalid_argument"
    assert mcp_server.graph_impact_tool("X", edge_types=["nada"])["code"] == "invalid_argument"
    st = mcp_server.graph_status_tool()
    assert st["built"] is True and st["stale"] is False
    nb = mcp_server.graph_neighbors_tool("CrearAfiliadoCommand", direction="in")
    assert any(i["type"] == "handles" for i in nb["incoming"])
