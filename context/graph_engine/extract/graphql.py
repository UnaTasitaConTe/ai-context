"""Extractor de GraphQL (también usado para los `gql` embebidos en TypeScript)."""
from __future__ import annotations

import re

from .common import line_of
from .model import FileFacts, TypeDecl

EXTENSIONS = (".graphql", ".gql")

_GQL_DEF = re.compile(
    r"^[ \t]*(?:extend\s+)?(?P<kind>type|input|interface|enum|union|scalar)\s+(?P<name>[A-Za-z_]\w*)"
    r"(?P<head>[^{=\n]*)(?P<open>\{|=)?", re.M)
_GQL_OP = re.compile(r"\b(?P<op>query|mutation|subscription)\b\s*(?P<name>[A-Za-z_]\w*)?[^{]*\{", re.M)
_GQL_SCALARS = {"String", "Int", "Float", "Boolean", "ID"}
_GQL_ROOTS = ("Query", "Mutation", "Subscription")
# Campo: nombre, argumentos opcionales (se consumen enteros) y tipo; vale con varios campos por línea.
_GQL_FIELD = re.compile(r"(?<![\w$])([A-Za-z_]\w*)\s*(?:\([^)]*\))?\s*:\s*\[?\s*([A-Za-z_]\w*)")
_GQL_TOKEN = re.compile(r"[{}]|([A-Za-z_]\w*)\s*(?=[({:\s])")


def _matching_brace(text: str, open_pos: int) -> int:
    depth = 0
    for i in range(open_pos, len(text)):
        if text[i] == "{":
            depth += 1
        elif text[i] == "}":
            depth -= 1
            if depth == 0:
                return i
    return len(text) - 1


def _root_selection(body: str) -> list[str]:
    """Campos de primer nivel de una operación (sin alias ni 'on'/'fragment')."""
    fields, depth = [], 0
    for tok in _GQL_TOKEN.finditer(body):
        text = tok.group(0)
        if text == "{":
            depth += 1
        elif text == "}":
            depth -= 1
        elif depth == 0 and tok.group(1):
            name = tok.group(1)
            is_alias = body[tok.end():tok.end() + 1] == ":"      # 'alias: campo' -> cuenta el campo
            if not is_alias and name not in fields and name not in ("on", "fragment"):
                fields.append(name)
    return fields


def graphql_operations(text: str, line_offset: int = 0) -> list[tuple[str, list[str], int]]:
    """(operación, campos raíz, línea) de documentos GraphQL (query/mutation/subscription)."""
    out = []
    for m in _GQL_OP.finditer(text):
        open_pos = m.end() - 1
        body = text[open_pos + 1:_matching_brace(text, open_pos)]
        out.append((m.group("op"), _root_selection(body), line_offset + line_of(text, m.start())))
    return out


def _add_implements(decl: TypeDecl, head: str) -> None:
    im = re.search(r"\bimplements\b(.*)", head)
    if im:
        decl.bases.extend((b, decl.line) for b in re.split(r"[&,\s]+", im.group(1)) if b)


def _add_fields(facts: FileFacts, decl: TypeDecl, clean: str, m: re.Match) -> None:
    body = clean[m.end():_matching_brace(clean, m.end() - 1)]
    for fm in _GQL_FIELD.finditer(body):
        ln = line_of(clean, m.end() + fm.start(1))
        tname = fm.group(2)
        if tname not in _GQL_SCALARS and tname not in decl.uses:
            decl.uses[tname] = ln
        if decl.name in _GQL_ROOTS:
            facts.root_fields.append((decl.name, fm.group(1), ln))


def _add_union_members(decl: TypeDecl, clean: str, m: re.Match) -> None:
    tail = clean[m.end():].split("\n", 1)[0]
    for b in re.split(r"[|\s]+", tail):
        if b and b not in decl.uses:
            decl.uses[b] = decl.line


def extract_graphql(path: str, text: str, is_test: bool = False) -> FileFacts:
    facts = FileFacts(path=path, lang="graphql", is_test=is_test)
    clean = re.sub(r"#.*?$", lambda m: " " * len(m.group(0)), text, flags=re.M)
    for m in _GQL_DEF.finditer(clean):
        decl = TypeDecl(name=m.group("name"), kind=m.group("kind"), line=line_of(clean, m.start("name")))
        _add_implements(decl, m.group("head") or "")
        if m.group("open") == "{":
            _add_fields(facts, decl, clean, m)
        elif m.group("open") == "=":                       # union X = A | B
            _add_union_members(decl, clean, m)
        facts.types.append(decl)
    facts.operations = graphql_operations(clean)
    return facts
