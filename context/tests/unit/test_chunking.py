from pathlib import Path

import pytest

from repo_context import bm25, paths, retrieval, tokens
from repo_context.chunking import make_chunks


def _resumen(chunks):
    return [(c["kind"], c["symbol"]) for c in chunks]


def test_csharp_parte_por_simbolo():
    text = (
        "using System;\n"
        "namespace Demo;\n"
        "public class Foo\n"
        "{\n"
        "    public int Bar(int x)\n"
        "    {\n"
        "        return x;\n"
        "    }\n"
        "}\n"
    )
    chunks = make_chunks("src/Foo.cs", text)
    assert _resumen(chunks) == [("header", None), ("class", "Foo"), ("method", "Bar")]
    assert all(c["lang"] == "csharp" and c["is_test"] is False for c in chunks)
    assert chunks[0]["start_line"] == 1


def test_python_distingue_clase_metodo_y_funcion():
    text = (
        "import os\n"
        "\n"
        "class A:\n"
        "    def m(self):\n"
        "        return 1\n"
        "\n"
        "def f():\n"
        "    return 2\n"
    )
    chunks = make_chunks("pkg/a.py", text)
    assert _resumen(chunks) == [
        ("header", None), ("class", "A"), ("method", "m"), ("function", "f"),
    ]


def test_markdown_por_encabezado_ignorando_bloques_de_codigo():
    text = "# Titulo\ntexto\n```\n# no es seccion\n```\n## Sub\nmas\n"
    chunks = make_chunks("docs/a.md", text)
    assert _resumen(chunks) == [("section", "Titulo"), ("section", "Sub")]


def test_graphql_por_definicion():
    text = "type Query {\n  a: Int\n}\n\ninput Foo {\n  b: Int\n}\n"
    chunks = make_chunks("schema.graphql", text)
    assert _resumen(chunks) == [("type", "Query"), ("input", "Foo")]


def test_fallback_por_bloques_con_solape():
    text = "\n".join(f"linea {i}" for i in range(250))
    chunks = make_chunks("notas.txt", text)
    assert [c["kind"] for c in chunks] == ["block"] * 3
    assert [(c["start_line"], c["end_line"]) for c in chunks] == [(1, 100), (91, 190), (181, 250)]


def test_simbolo_grande_se_subdivide_conservando_el_nombre():
    text = "def big():\n" + "    x = 1\n" * 399
    chunks = make_chunks("pkg/big.py", text)
    assert len(chunks) == 3
    assert {c["symbol"] for c in chunks} == {"big"}


def test_ids_deterministas_y_unicos():
    text = "def a():\n    return 1\n\ndef b():\n    return 2\n"
    uno = make_chunks("m.py", text)
    dos = make_chunks("m.py", text)
    assert [c["id"] for c in uno] == [c["id"] for c in dos]
    assert len({c["id"] for c in uno}) == len(uno)


@pytest.mark.parametrize("ruta,esperado", [
    ("tests/FooTests.cs", True),
    ("src/Foo.cs", False),
    ("web/app.spec.ts", True),
    ("web/app.ts", False),
])
def test_detecta_archivos_de_prueba(ruta, esperado):
    assert tokens.is_test_path(ruta) is esperado


def test_tokenize_separa_camel_y_pliega_tildes():
    toks = tokens.tokenize("YieldAmount Validación")
    assert {"yieldamount", "yield", "amount", "validacion"} <= set(toks)


@pytest.mark.parametrize("ruta,esperado", [
    ("src/a.cs", True),
    ("Dockerfile", True),
    ("web/app.ts", True),
    ("notas.xyz", False),
    (".env", False),
    ("appsettings.json", False),
    ("package-lock.json", False),
    ("web/app.min.js", False),
    ("bin/Debug/a.cs", False),
    ("node_modules/x/index.js", False),
])
def test_eligible(tmp_path, ruta, esperado):
    assert paths.eligible(tmp_path / Path(ruta), tmp_path) is esperado


def test_search_ordena_por_simbolo_sin_tocar_valkey(monkeypatch):
    archivos = {
        "src/OrderService.cs": (
            "public class OrderService\n{\n"
            "    public void CreateOrder(int id)\n    {\n        var x = id;\n    }\n}\n"
        ),
        "src/Other.cs": "public class Other\n{\n    public void Run()\n    {\n    }\n}\n",
        "tests/OrderServiceTests.cs": (
            "public class OrderServiceTests\n{\n"
            "    public void CreateOrder_Works()\n    {\n    }\n}\n"
        ),
    }
    chunks = []
    for ruta, texto in archivos.items():
        chunks += make_chunks(ruta, texto)
    modelo = bm25.build_model(chunks)
    modelo["version"] = "test"
    monkeypatch.setattr(bm25, "load_model", lambda root: modelo)

    res = retrieval.search("ignorado", "CreateOrder", max_results=5)
    assert res["returned"] >= 1
    assert res["results"][0]["path"] == "src/OrderService.cs"

    sin_tests = retrieval.search("ignorado", "CreateOrder", exclude_tests=True)
    assert all(not r["is_test"] for r in sin_tests["results"])


def test_modelos_ociosos_se_descargan(monkeypatch):
    monkeypatch.setattr(bm25, "_CORPUS_CACHE", {"a": {"version": "1"}, "b": {"version": "1"}})
    monkeypatch.setattr(bm25, "_LAST_USED", {"a": 1000.0, "b": 9000.0})
    assert bm25.evict_idle(3600, now=10_000.0) == ["a"]
    assert list(bm25._CORPUS_CACHE) == ["b"] and bm25.loaded_repo_ids() == ["b"]
    assert bm25.evict_idle(3600, now=10_000.0) == []
