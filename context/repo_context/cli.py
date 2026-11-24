import argparse, json

from .indexer import index, stats, clear, IndexLockedError, RootUnavailableError
from .retrieval import search, outline
from . import registry
from . import config


def _index_one(project, full):
    try:
        result = index(project["root"], full)
    except IndexLockedError as exc:
        return {"id": project["id"], "name": project["name"],
                "status": "locked", "message": str(exc)}
    except RootUnavailableError as exc:
        return {"id": project["id"], "name": project["name"],
                "status": "unavailable", "message": str(exc)}
    return {"id": project["id"], "name": project["name"], **result}


def cmd_index_all(full):
    results = [
        _index_one(p, full)
        for p in registry.list_projects()
        if p.get("enabled", True)
    ]
    return {"projects": len(results), "results": results}


def cmd_index_project(project_id, full):
    project = next(
        (p for p in registry.list_projects() if p["id"] == project_id), None
    )
    if not project:
        return {"error": f"Proyecto no registrado: {project_id}"}
    return _index_one(project, full)


def _guard(root):
    """Resuelve `--root` contra el registro central.

    Devuelve (raíz_del_proyecto, None) o (None, error). Evita indexar o consultar
    carpetas arbitrarias (p. ej. un workspace fuera de C:\\REPOSITORIOS o no
    registrado) cuando un hook ejecuta `index --root .`.
    """
    try:
        ws = registry.normalize(root)
    except OSError as exc:
        return None, {"status": "error", "message": str(exc)}
    if not registry.is_within_root(ws):
        return None, {"status": "out_of_scope",
                      "message": f"{ws} está fuera de {registry.REPOSITORY_ROOT}; no se indexa."}
    project = registry.find_for_workspace(ws)
    if not project:
        return None, {"status": "unregistered",
                      "message": f"{ws} no está registrado en projects.json; no se indexa."}
    if not project.get("enabled", True):
        return None, {"status": "disabled", "message": f"{project['id']} está deshabilitado."}
    return project["root"], None


def cmd_bench(root, queries, repeat):
    """Mide el arranque del modelo (frío) y las búsquedas (calientes)."""
    import time
    from . import bm25
    bm25.clear_cache()
    t0 = time.perf_counter()
    model = bm25.load_model(root)
    cold = time.perf_counter() - t0
    rows = []
    for q in queries:
        times, last = [], None
        for _ in range(repeat):
            t = time.perf_counter()
            last = search(root, q)
            times.append((time.perf_counter() - t) * 1000)
        times.sort()
        rows.append({"query": q, "p50_ms": round(times[len(times) // 2], 1),
                     "max_ms": round(times[-1], 1), "matched": last["matched"],
                     "response_tokens": last["approx_tokens"]})
    return {"model_load_s": round(cold, 2), "docs": model["n_docs"], "queries": rows}


def cmd_eval(root, path):
    """Calidad de recuperación.

    Archivo JSON: lista de casos con `query` y la ruta esperada, ya sea
    `expect_path` (subcadena, formato original) o `expected_paths` (lista de
    subcadenas; el rango del caso es el del PRIMER resultado que coincide con
    cualquiera de ellas). `category` es opcional y habilita el desglose.
    Reporta recall@1/@5/@10 y MRR sobre los 10 primeros resultados.
    """
    cases = json.loads(open(path, encoding="utf-8").read())
    detail, by_cat = [], {}
    totals = {"r1": 0, "r5": 0, "r10": 0, "rr": 0.0}
    for case in cases:
        expected = case.get("expected_paths") or [case["expect_path"]]
        expected = [e.lower() for e in expected]
        res = search(root, case["query"], max_results=10, max_chars=200000)["results"]
        rank = next((i + 1 for i, r in enumerate(res)
                     if any(e in r["path"].lower() for e in expected)), None)
        row = {"r1": rank == 1, "r5": bool(rank and rank <= 5),
               "r10": bool(rank and rank <= 10), "rr": 1 / rank if rank else 0.0}
        for k in totals:
            totals[k] += row[k]
        cat = by_cat.setdefault(case.get("category", "-"), {"n": 0, "r1": 0, "r5": 0, "r10": 0, "rr": 0.0})
        cat["n"] += 1
        for k in totals:
            cat[k] += row[k]
        detail.append({"id": case.get("id"), "category": case.get("category"),
                       "query": case["query"], "rank": rank})
    n = max(1, len(cases))
    return {"cases": len(cases), "recall@1": round(totals["r1"] / n, 3),
            "recall@5": round(totals["r5"] / n, 3), "recall@10": round(totals["r10"] / n, 3),
            "mrr": round(totals["rr"] / n, 3),
            "by_category": {c: {"n": v["n"], "recall@5": round(v["r5"] / v["n"], 3),
                                "recall@10": round(v["r10"] / v["n"], 3),
                                "mrr": round(v["rr"] / v["n"], 3)}
                            for c, v in by_cat.items()},
            "detail": detail}


def main():
    p = argparse.ArgumentParser(config.TOOL_NAME)
    sub = p.add_subparsers(dest="cmd", required=True)

    # Comandos por repositorio individual (compatibilidad existente).
    for name in ("index", "status", "clear"):
        sp = sub.add_parser(name)
        sp.add_argument("--root", default=".")
        if name == "index":
            sp.add_argument("--full", action="store_true")

    sp = sub.add_parser("bench")
    sp.add_argument("--root", default=".")
    sp.add_argument("--query", action="append", required=True)
    sp.add_argument("--repeat", type=int, default=5)

    sp = sub.add_parser("eval")
    sp.add_argument("--root", default=".")
    sp.add_argument("--file", required=True)

    sp = sub.add_parser("search")
    sp.add_argument("--root", default=".")
    sp.add_argument("--query", required=True)
    sp.add_argument("--max-results", type=int, default=5)
    sp.add_argument("--max-chars", type=int, default=10000)
    sp.add_argument("--exclude-tests", action="store_true")
    sp.add_argument("--kind", default=None)
    sp.add_argument("--path-glob", default=None)

    sp = sub.add_parser("outline")
    sp.add_argument("--root", default=".")
    sp.add_argument("--path-glob", default=None)
    sp.add_argument("--max-symbols", type=int, default=150)
    sp.add_argument("--offset", type=int, default=0)
    sp.add_argument("--signatures", action="store_true")
    sp.add_argument("--layout", choices=("grouped", "flat"), default="grouped")

    # Registro central multi-repositorio.
    sub.add_parser("discover")

    sp = sub.add_parser("register-discovered")

    sp = sub.add_parser("register")
    sp.add_argument("--path", required=True)
    sp.add_argument("--name", default=None)

    sub.add_parser("list")

    sp = sub.add_parser("index-all")
    sp.add_argument("--full", action="store_true")

    sp = sub.add_parser("index-project")
    sp.add_argument("--project-id", required=True)
    sp.add_argument("--full", action="store_true")

    sp = sub.add_parser("status-all")

    sp = sub.add_parser("resolve")
    sp.add_argument("--workspace", required=True)

    a = p.parse_args()
    if a.cmd in ("index", "status", "clear", "search", "outline", "bench", "eval"):
        guarded, error = _guard(a.root)
        if error:
            print(json.dumps(error, ensure_ascii=False, indent=2))
            return
        a.root = guarded
    if a.cmd == "bench":
        result = cmd_bench(a.root, a.query, a.repeat)
    elif a.cmd == "eval":
        result = cmd_eval(a.root, a.file)
    elif a.cmd == "index":
        try:
            result = index(a.root, a.full)
        except IndexLockedError as exc:
            result = {"status": "locked", "message": str(exc)}
        except RootUnavailableError as exc:
            result = {"status": "unavailable", "message": str(exc)}
    elif a.cmd == "status":
        result = stats(a.root)
    elif a.cmd == "clear":
        result = clear(a.root)
    elif a.cmd == "search":
        result = search(a.root, a.query, a.max_results, a.max_chars,
                        exclude_tests=a.exclude_tests, kind=a.kind, path_glob=a.path_glob)
    elif a.cmd == "outline":
        result = outline(a.root, a.path_glob, a.max_symbols, offset=a.offset,
                         signatures=a.signatures, layout=a.layout)
    elif a.cmd == "discover":
        result = {"projects": registry.discover()}
    elif a.cmd == "register-discovered":
        result = registry.register_discovered()
    elif a.cmd == "register":
        try:
            result = registry.register(a.path, a.name)
        except ValueError as exc:
            result = {"status": "error", "error": str(exc)}
    elif a.cmd == "list":
        result = {"projects": registry.list_projects()}
    elif a.cmd == "index-all":
        result = cmd_index_all(a.full)
    elif a.cmd == "index-project":
        result = cmd_index_project(a.project_id, a.full)
    elif a.cmd == "status-all":
        result = {
            "projects": [
                {"id": p["id"], "name": p["name"], "root": p["root"], **stats(p["root"])}
                for p in registry.list_projects()
                if p.get("enabled", True)
            ]
        }
    elif a.cmd == "resolve":
        project = registry.find_for_workspace(a.workspace)
        result = {"workspace": a.workspace, "project": project}
    else:
        result = {"error": "comando desconocido"}
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
