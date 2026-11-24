"""Casos conocidos y medición del Graph Engine (Fase 6, paso 6.6).

  python eval/graph_eval.py cases <raíz del repo> <salida.json>   genera los casos (reglas independientes)
  python eval/graph_eval.py measure <raíz del repo> <casos.json>   mide recall sobre el grafo

Los casos no salen del extractor del grafo sino de reglas más simples y distintas:
- handles: la clase es el nombre del archivo `*Handler.cs`; el comando, el primer argumento
  genérico de `I(Command|Query|Request)Handler<...>` en su texto.
- implements: `XRepository` implementa `IXRepository` si ambos existen como archivos.
- inherits: líneas `class X ... : Entity` o `: AggregateRoot` (con o sin genéricos).
"""
from __future__ import annotations

import json
import os
import random
import re
import sys

SKIP = {"bin", "obj", ".git", "node_modules"}
SAMPLE = 25


def _walk(root: str):
    for dp, dn, fn in os.walk(root):
        dn[:] = [d for d in dn if d not in SKIP]
        for f in fn:
            if f.endswith(".cs"):
                p = os.path.join(dp, f)
                yield os.path.relpath(p, root).replace("\\", "/"), p


def cases(root: str) -> list[dict]:
    files = dict(_walk(root))
    by_stem = {os.path.splitext(os.path.basename(r))[0]: r for r in files}
    handles, implements, inherits = [], [], []
    for rel, p in files.items():
        stem = os.path.splitext(os.path.basename(rel))[0]
        text = open(p, encoding="utf-8-sig", errors="replace").read()
        if stem.endswith("Handler") and "/test" not in rel.lower():
            m = re.search(r"I(?:Command|Query|Request)Handler<\s*(\w+)", text)
            if m and re.search(rf"\bclass\s+{stem}\b", text) and m.group(1) in by_stem:
                handles.append({"type": "handles", "src": stem, "dst": m.group(1), "path": rel})
        if stem.endswith("Repository") and not stem.startswith("I") and f"I{stem}" in by_stem:
            if re.search(rf"\bclass\s+{stem}\b[^{{]*\bI{stem}\b", text):
                implements.append({"type": "implements", "src": stem, "dst": f"I{stem}", "path": rel})
        for m in re.finditer(r"\bclass\s+(\w+)[^{;\n]*:\s*(Entity|AggregateRoot)\b", text):
            inherits.append({"type": "inherits", "src": m.group(1), "dst": m.group(2), "path": rel})
    rnd = random.Random(20261123)
    out = []
    for group in (handles, implements, inherits):
        group.sort(key=lambda c: (c["path"], c["src"]))
        out += rnd.sample(group, min(SAMPLE, len(group)))
    return out


def measure(root: str, case_list: list[dict]) -> dict:
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
    from graph_engine.build import GraphBuilder
    from graph_engine.extract import extract
    facts = [extract(r, open(p, encoding="utf-8-sig", errors="replace").read(), "/test" in r.lower())
             for r, p in _walk(root)]
    nodes, edges = GraphBuilder([f for f in facts if f]).build()
    names = {n.id: n.name for n in nodes}
    have = {(names.get(e.src), names.get(e.dst), e.type): e.confidence for e in edges}
    result, misses = {}, []
    for t in ("handles", "implements", "inherits"):
        group = [c for c in case_list if c["type"] == t]
        hits = [c for c in group if (c["src"], c["dst"], t) in have]
        high = [c for c in hits if have[(c["src"], c["dst"], t)] == "high"]
        result[t] = {"cases": len(group), "found": len(hits), "high": len(high),
                     "recall": round(len(hits) / len(group), 3) if group else None}
        misses += [c for c in group if c not in hits]
    low = sum(1 for e in edges if e.type == "uses" and e.confidence == "low")
    uses = sum(1 for e in edges if e.type == "uses")
    result["uses_low_rate"] = round(low / uses, 3) if uses else None
    result["misses"] = misses
    return result


if __name__ == "__main__":
    cmd, root, path = sys.argv[1:4]
    if cmd == "cases":
        data = cases(root)
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=1)
            fh.write("\n")
        print(f"{len(data)} casos en {path}")
    else:
        print(json.dumps(measure(root, json.load(open(path, encoding="utf-8"))), ensure_ascii=False, indent=1))
