"""Extractor de TypeScript / JavaScript."""
from __future__ import annotations

import re

from .common import IDENT_ANY, collect_uses, line_of, simple_name, split_top_level, strip_noise
from .graphql import graphql_operations
from .model import FileFacts, TypeDecl

EXTENSIONS = (".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs")

_TS_IMPORT = re.compile(
    r"^\s*(?:import|export)\s+(?:type\s+)?(?P<what>[\s\S]*?)\s*from\s*['\"](?P<mod>[^'\"]+)['\"]"
    r"|^\s*import\s+['\"](?P<bare>[^'\"]+)['\"]", re.M)
_TS_TYPE = re.compile(
    r"^[ \t]*(?:export\s+)?(?:default\s+)?(?:declare\s+)?(?:abstract\s+)?"
    r"(?P<kind>class|interface|enum)\s+(?P<name>[A-Za-z_$][\w$]*)(?P<head>[^{]*)\{", re.M)
_TS_GQL = re.compile(r"\bgql\s*`(?P<body>[\s\S]*?)`")


def _ts_imported_names(what: str) -> list[str]:
    names = []
    what = what.strip()
    if what.startswith("* as"):
        return [what.split()[-1]]
    m = re.match(r"([A-Za-z_$][\w$]*)\s*,?", what)
    if m and not what.startswith("{"):
        names.append(m.group(1))                          # import Default, { A } from
    brace = re.search(r"\{([^}]*)\}", what)
    if brace:
        for part in brace.group(1).split(","):
            part = part.strip().replace("type ", "")
            if part:
                names.append(part.split(" as ")[-1].strip())
    return names


def _embedded_operations(text: str) -> list[tuple[str, list[str], int]]:
    """Operaciones GraphQL embebidas en plantillas gql`...`."""
    ops = []
    for m in _TS_GQL.finditer(text):
        ops.extend(graphql_operations(m.group("body"), line_of(text, m.start("body")) - 1))
    return ops


def _imports(text: str) -> list[tuple[str, list[str], int]]:
    """Sobre el texto original: los módulos son cadenas."""
    out = []
    for m in _TS_IMPORT.finditer(text):
        mod = m.group("mod") or m.group("bare")
        names = _ts_imported_names(m.group("what") or "") if m.group("mod") else []
        out.append((mod, names, line_of(text, m.start())))
    return out


def _add_bases(decl: TypeDecl, head: str) -> None:
    for kw in ("extends", "implements"):
        km = re.search(rf"\b{kw}\b([^{{]*?)(?=\bimplements\b|$)", head)
        if not km:
            continue
        names = (simple_name(b) for b in split_top_level(km.group(1)))
        decl.bases.extend((name, decl.line) for name in names if name)


def _declaration(clean: str, m: re.Match) -> TypeDecl:
    decl = TypeDecl(name=m.group("name"), kind=m.group("kind"), line=line_of(clean, m.start("name")))
    _add_bases(decl, m.group("head"))
    return decl


def extract_typescript(path: str, text: str, is_test: bool = False) -> FileFacts:
    facts = FileFacts(path=path, lang="typescript", is_test=is_test)
    facts.operations.extend(_embedded_operations(text))
    clean = strip_noise(text)
    facts.imports = _imports(text)
    facts.types = [_declaration(clean, m) for m in _TS_TYPE.finditer(clean)]
    wanted = {n for _, names, _ in facts.imports for n in names} | {d.name for d in facts.types}
    collect_uses(clean.splitlines(), facts.types, IDENT_ANY,
                 lambda name, d: name in wanted and name != d.name)
    return facts
