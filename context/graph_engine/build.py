"""Construcción del grafo a partir de los hechos por archivo (Fase 6).

Nodos: `file:<ruta>` y `type:<lenguaje>:<nombre calificado>`. Aristas con evidencia (ruta,
línea, sha256) y confianza: `high` si el nombre se resuelve a un único tipo (por namespace,
using o import), `low` si es ambiguo (se une a todos los candidatos) o heurístico.
"""
from __future__ import annotations

import posixpath
import re
from dataclasses import dataclass

from .extract import FileFacts

EDGE_TYPES = ("declares", "inherits", "implements", "handles", "uses", "tests", "imports", "resolves")
_TS_EXT_TRY = ("", ".ts", ".tsx", ".js", ".jsx", ".mts", ".cts", "/index.ts", "/index.tsx", "/index.js")


@dataclass(frozen=True)
class Node:
    id: str
    kind: str
    name: str
    fqname: str
    lang: str
    path: str
    line: int


@dataclass
class Edge:
    src: str
    dst: str
    type: str
    confidence: str
    path: str
    line: int
    sha256: str | None


def type_id(lang: str, fqname: str) -> str:
    return f"type:{lang}:{fqname}"


def file_id(path: str) -> str:
    return f"file:{path}"


def _pascal(name: str) -> str:
    return name[:1].upper() + name[1:]


class GraphBuilder:
    def __init__(self, facts: list[FileFacts], shas: dict[str, str] | None = None):
        self.facts = facts
        self.shas = shas or {}
        self.nodes: dict[str, Node] = {}
        self.edges: dict[tuple[str, str, str], Edge] = {}
        self.by_name: dict[tuple[str, str], list[Node]] = {}     # (lang, nombre simple) -> tipos
        self.file_types: dict[str, dict[str, Node]] = {}          # ruta -> nombre -> tipo
        self.paths = {f.path for f in facts}

    # ------------------------------------------------------------------ #
    def _add_edge(self, src: str, dst: str, etype: str, conf: str, path: str, line: int) -> None:
        if src == dst:
            return
        key = (src, dst, etype)
        old = self.edges.get(key)
        if old is None or (old.confidence == "low" and conf == "high"):
            self.edges[key] = Edge(src, dst, etype, conf, path, line, self.shas.get(path))

    def _declare(self) -> None:
        for f in self.facts:
            self.nodes[file_id(f.path)] = Node(file_id(f.path), "file", posixpath.basename(f.path), f.path,
                                               f.lang, f.path, 1)
            ns = f.namespaces[0] if f.namespaces else ""
            for d in f.types:
                if f.lang == "csharp":
                    fq = f"{ns}.{d.name}" if ns else d.name
                elif f.lang == "typescript":
                    fq = f"{f.path}#{d.name}"
                else:
                    fq = d.name
                nid = type_id(f.lang, fq)
                node = Node(nid, d.kind, d.name, fq, f.lang, f.path, d.line)
                if nid not in self.nodes:                  # clases partial: un solo nodo
                    self.nodes[nid] = node
                    self.by_name.setdefault((f.lang, d.name), []).append(node)
                node = self.nodes[nid]
                self.file_types.setdefault(f.path, {})[d.name] = node
                self._add_edge(file_id(f.path), nid, "declares", "high", f.path, d.line)

    # ------------------------------------------------------------------ #
    def _resolve_cs(self, f: FileFacts, name: str) -> tuple[list[Node], str]:
        cands = self.by_name.get(("csharp", name), [])
        if len(cands) <= 1:
            return cands, "high"
        scope = set(f.namespaces) | set(f.usings)
        narrowed = [c for c in cands if c.fqname.rsplit(".", 1)[0] in scope]
        if len(narrowed) == 1:
            return narrowed, "high"
        return (narrowed or cands), "low"

    def _ts_module_path(self, f: FileFacts, mod: str) -> str | None:
        if not mod.startswith("."):
            return None
        base = posixpath.normpath(posixpath.join(posixpath.dirname(f.path), mod))
        for ext in _TS_EXT_TRY:
            if base + ext in self.paths:
                return base + ext
        return None

    def _resolve_ts(self, f: FileFacts, name: str) -> tuple[list[Node], str]:
        local = self.file_types.get(f.path, {}).get(name)
        if local:
            return [local], "high"
        for mod, names, _ in f.imports:
            if name in names:
                target = self._ts_module_path(f, mod)
                if target and name in self.file_types.get(target, {}):
                    return [self.file_types[target][name]], "high"
        return [], "low"

    def _resolve(self, f: FileFacts, name: str) -> tuple[list[Node], str]:
        if f.lang == "csharp":
            return self._resolve_cs(f, name)
        if f.lang == "typescript":
            return self._resolve_ts(f, name)
        cands = self.by_name.get(("graphql", name), [])
        return cands, ("high" if len(cands) == 1 else "low")

    # ------------------------------------------------------------------ #
    def _relations(self) -> None:
        for f in self.facts:
            if f.lang == "typescript":
                for mod, _, line in f.imports:
                    target = self._ts_module_path(f, mod)
                    if target:
                        self._add_edge(file_id(f.path), file_id(target), "imports", "high", f.path, line)
            for d in f.types:
                me = self.file_types[f.path][d.name]
                for i, (base, line) in enumerate(d.bases):
                    targets, conf = self._resolve(f, base)
                    for t in targets:
                        is_iface = t.kind == "interface" or (f.lang == "csharp" and re.match(r"I[A-Z]", base))
                        etype = "implements" if is_iface and not (me.kind == "interface") else "inherits"
                        self._add_edge(me.id, t.id, etype, conf, f.path, line)
                for cmd, line in d.handles:
                    targets, conf = self._resolve(f, cmd)
                    for t in targets:
                        self._add_edge(me.id, t.id, "handles", conf, f.path, line)
                bases = {b for b, _ in d.bases}
                for name, line in d.uses.items():
                    if name in bases:
                        continue
                    targets, conf = self._resolve(f, name)
                    for t in targets:
                        self._add_edge(me.id, t.id, "tests" if f.is_test else "uses", conf, f.path, line)
                if f.is_test:                               # XTests -> X
                    for suffix in ("Tests", "Test", "Spec"):
                        if d.name.endswith(suffix) and len(d.name) > len(suffix):
                            targets, conf = self._resolve(f, d.name[:-len(suffix)])
                            for t in targets:
                                self._add_edge(me.id, t.id, "tests", conf, f.path, d.line)

    def _resolves(self) -> None:
        """Enlace heurístico GraphQL -> C#: campo raíz u operación con el mismo nombre (confianza low)."""
        fields: list[tuple[str, str, int, str]] = []
        for f in self.facts:
            for root, name, line in f.root_fields:
                fields.append((name, f.path, line, type_id("graphql", root)))
            for _, names, line in f.operations:
                for name in names:
                    fields.append((name, f.path, line, file_id(f.path)))
        if not fields:
            return
        cs_types = [n for (lang, _), ns in self.by_name.items() if lang == "csharp" for n in ns]
        for name, path, line, src in fields:
            p = _pascal(name)
            for t in cs_types:
                if t.name == p or (t.name.startswith(p) and t.name[len(p):] in (
                        "Query", "Command", "Handler", "QueryHandler", "CommandHandler", "Resolver")):
                    self._add_edge(src, t.id, "resolves", "low", path, line)

    def build(self) -> tuple[list[Node], list[Edge]]:
        self._declare()
        self._relations()
        self._resolves()
        return list(self.nodes.values()), list(self.edges.values())
