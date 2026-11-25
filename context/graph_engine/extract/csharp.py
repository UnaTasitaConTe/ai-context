"""Extractor de C#."""
from __future__ import annotations

import re

from .common import IDENT_UPPER, Lines, collect_uses, generic_args, simple_name, split_top_level, strip_noise
from .model import CS_HANDLER_IFACES, FileFacts, TypeDecl

EXTENSIONS = (".cs",)

_CS_NAMESPACE = re.compile(r"^\s*namespace\s+([\w.]+)", re.M)
_CS_USING = re.compile(r"^\s*(?:global\s+)?using\s+(?:static\s+)?(?:(\w+)\s*=\s*)?([\w.]+)\s*;", re.M)
_CS_TYPE = re.compile(
    r"(?:^|(?<=[;{}]))[ \t]*(?:\[[^\]\n]*\][ \t]*)*"
    r"(?:(?:public|private|protected|internal|static|sealed|abstract|partial|readonly|ref|unsafe|new|file)\s+)*"
    r"(?P<kind>class|interface|record\s+struct|record\s+class|record|struct|enum)\s+(?P<name>[A-Za-z_]\w*)",
    re.M)
_CS_KEYWORDS = {
    "String", "Int32", "Int64", "Boolean", "Decimal", "Double", "Guid", "DateTime", "DateTimeOffset", "TimeSpan",
    "Task", "ValueTask", "List", "IList", "IEnumerable", "ICollection", "IReadOnlyList", "IReadOnlyCollection",
    "Dictionary", "IDictionary", "HashSet", "Func", "Action", "Exception", "Object", "CancellationToken",
    "Nullable", "Array", "Enumerable", "Math", "Convert", "Console", "Environment", "Path", "File", "Type",
}
_CS_SKIP = _CS_KEYWORDS | set(CS_HANDLER_IFACES)
_CS_HEAD_STOP = re.compile(r"\{|;|\bwhere\b")
_CS_OWN_GENERICS = re.compile(r"^\s*<[^>]*>")
_CS_PRIMARY_CTOR = re.compile(r"^\s*\([^)]*\)")


def _type_head(clean: str, name_end: int) -> tuple[str, int]:
    """Texto tras el nombre hasta '{', ';' o 'where' (puede ocupar varias líneas).

    Quita los genéricos propios y el constructor primario; devuelve el texto y cuántos
    caracteres se quitaron al inicio (para recalcular la línea).
    """
    stop = _CS_HEAD_STOP.search(clean, name_end, name_end + 2000)
    head = clean[name_end:stop.start() if stop else name_end + 300]
    trimmed = _CS_PRIMARY_CTOR.sub("", _CS_OWN_GENERICS.sub("", head))
    return trimmed, len(head) - len(trimmed)


def _add_handled(decl: TypeDecl, name: str, base: str, line: int) -> None:
    if name not in CS_HANDLER_IFACES:
        return
    args = generic_args(base)
    if args:
        decl.handles.append((simple_name(args[0]), line))


def _add_bases(decl: TypeDecl, base_list: str, line: int) -> None:
    for b in split_top_level(base_list):
        b = b.split("(", 1)[0].strip()             # record X(..) : Base(args)
        name = simple_name(b)
        if not name or not name[0].isalpha():
            continue
        decl.bases.append((name, line))
        _add_handled(decl, name, b, line)


def _declaration(clean: str, m: re.Match, pos: Lines) -> TypeDecl:
    kind = m.group("kind").split()[0]
    decl = TypeDecl(name=m.group("name"), kind=kind, line=pos.of(m.start("name")))
    head, offset = _type_head(clean, m.end())
    colon = head.find(":")
    if colon >= 0 and kind != "enum":
        _add_bases(decl, head[colon + 1:], pos.of(m.end() + offset + colon))
    return decl


def extract_csharp(path: str, text: str, is_test: bool = False) -> FileFacts:
    facts = FileFacts(path=path, lang="csharp", is_test=is_test)
    clean = strip_noise(text)
    pos = Lines(clean)
    facts.namespaces = [m.group(1) for m in _CS_NAMESPACE.finditer(clean)]
    # los alias (using X = ...) no son namespaces
    facts.usings = [m.group(2) for m in _CS_USING.finditer(clean) if not m.group(1)]
    facts.types = [_declaration(clean, m, pos) for m in _CS_TYPE.finditer(clean)]
    collect_uses(clean.splitlines(), facts.types, IDENT_UPPER,
                 lambda name, d: name != d.name and name not in _CS_SKIP)
    return facts
