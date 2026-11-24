"""Extracción de hechos por archivo para el Graph Engine (Fase 6).

Reconocedores léxicos (regex), no compiladores: lo mismo que usa el indexador. Cada
función recibe el texto de un archivo y devuelve hechos con la línea (1-based) donde
aparecen. La resolución de nombres entre archivos se hace en `build.py`.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

# --------------------------------------------------------------------------- #
# Modelo
# --------------------------------------------------------------------------- #
CS_HANDLER_IFACES = {"ICommandHandler", "IQueryHandler", "IRequestHandler", "INotificationHandler",
                     "IStreamRequestHandler"}


@dataclass
class TypeDecl:
    name: str
    kind: str                      # class, interface, record, struct, enum, type, input, union, scalar
    line: int
    bases: list[tuple[str, int]] = field(default_factory=list)      # (nombre simple, línea)
    handles: list[tuple[str, int]] = field(default_factory=list)    # (comando/consulta, línea)
    uses: dict[str, int] = field(default_factory=dict)              # nombre -> primera línea


@dataclass
class FileFacts:
    path: str
    lang: str
    is_test: bool = False
    namespaces: list[str] = field(default_factory=list)
    usings: list[str] = field(default_factory=list)                 # C#: namespaces importados
    imports: list[tuple[str, list[str], int]] = field(default_factory=list)  # TS: (módulo, nombres, línea)
    types: list[TypeDecl] = field(default_factory=list)
    operations: list[tuple[str, list[str], int]] = field(default_factory=list)  # GraphQL: (op, campos raíz, línea)
    root_fields: list[tuple[str, str, int]] = field(default_factory=list)       # GraphQL: (Query/Mutation, campo, línea)


# --------------------------------------------------------------------------- #
# Utilidades
# --------------------------------------------------------------------------- #
_LINE_COMMENT = re.compile(r"//.*?$", re.M)
_BLOCK_COMMENT = re.compile(r"/\*.*?\*/", re.S)
_STRING = re.compile(r'@?"(?:[^"\\\n]|\\.)*"|\'(?:[^\'\\\n]|\\.)*\'')
_IDENT_UPPER = re.compile(r"\b([A-Z][A-Za-z0-9_]*)\b")
_IDENT_ANY = re.compile(r"\b([A-Za-z_$][\w$]*)\b")


def _blank(match: re.Match) -> str:
    """Sustituye conservando los saltos de línea (para no mover los números de línea)."""
    s = match.group(0)
    return " " * len(s) if "\n" not in s else "\n".join(" " * len(p) for p in s.split("\n"))


def strip_noise(text: str) -> str:
    """Quita comentarios y literales de cadena sin alterar la numeración de líneas."""
    text = _BLOCK_COMMENT.sub(_blank, text)
    text = _STRING.sub(_blank, text)
    return _LINE_COMMENT.sub(_blank, text)


def split_top_level(s: str, sep: str = ",") -> list[str]:
    """Divide por `sep` fuera de <>, (), [] y {}."""
    out, depth, cur = [], 0, []
    for ch in s:
        if ch in "<([{":
            depth += 1
        elif ch in ">)]}":
            depth -= 1
        if ch == sep and depth == 0:
            out.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
    out.append("".join(cur))
    return [p.strip() for p in out if p.strip()]


def generic_args(s: str) -> list[str]:
    """Argumentos genéricos de primer nivel: 'X<A, B<C>>' -> ['A', 'B<C>']."""
    i = s.find("<")
    if i < 0 or not s.endswith(">"):
        return []
    return split_top_level(s[i + 1:-1])


def simple_name(s: str) -> str:
    """'Ns.Tipo<T>?' o 'Tipo[]' -> 'Tipo'."""
    s = s.strip()
    s = s.split("<", 1)[0].rstrip("?[] ")
    return s.rsplit(".", 1)[-1]


def _line_of(text: str, pos: int) -> int:
    return text.count("\n", 0, pos) + 1


class _Lines:
    """Número de línea por posición con búsqueda binaria (evita contar desde 0 cada vez)."""

    def __init__(self, text: str):
        import bisect
        self._bisect = bisect.bisect_right
        self._starts = [i for i, ch in enumerate(text) if ch == "\n"]

    def of(self, pos: int) -> int:
        return self._bisect(self._starts, pos - 1) + 1 if pos > 0 else 1


def _regions(decls: list[TypeDecl], total_lines: int) -> list[tuple[TypeDecl, int, int]]:
    """Cada tipo abarca desde su declaración hasta la siguiente (aproximación por regex)."""
    out = []
    ordered = sorted(decls, key=lambda d: d.line)
    for i, d in enumerate(ordered):
        end = ordered[i + 1].line - 1 if i + 1 < len(ordered) else total_lines
        out.append((d, d.line, end))
    return out


def _collect_uses(lines: list[str], decls: list[TypeDecl], pattern: re.Pattern, skip: set[str]) -> None:
    for d, start, end in _regions(decls, len(lines)):
        for n in range(start, end + 1):
            for m in pattern.finditer(lines[n - 1]):
                name = m.group(1)
                if name != d.name and name not in skip and name not in d.uses:
                    d.uses[name] = n


# --------------------------------------------------------------------------- #
# C#
# --------------------------------------------------------------------------- #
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


_CS_HEAD_STOP = re.compile(r"\{|;|\bwhere\b")
_CS_OWN_GENERICS = re.compile(r"^\s*<[^>]*>")
_CS_PRIMARY_CTOR = re.compile(r"^\s*\([^)]*\)")


def extract_csharp(path: str, text: str, is_test: bool = False) -> FileFacts:
    facts = FileFacts(path=path, lang="csharp", is_test=is_test)
    clean = strip_noise(text)
    lines = clean.splitlines()
    pos = _Lines(clean)
    facts.namespaces = [m.group(1) for m in _CS_NAMESPACE.finditer(clean)]
    for m in _CS_USING.finditer(clean):
        if not m.group(1):              # los alias no son namespaces
            facts.usings.append(m.group(2))
    for m in _CS_TYPE.finditer(clean):
        kind = m.group("kind").split()[0]
        decl = TypeDecl(name=m.group("name"), kind=kind, line=pos.of(m.start("name")))
        # Lista base: desde el final del nombre hasta '{', ';' o 'where' (puede ocupar varias líneas).
        stop = _CS_HEAD_STOP.search(clean, m.end(), m.end() + 2000)
        head_start = m.end()
        head = clean[head_start:stop.start() if stop else head_start + 300]
        trimmed = _CS_PRIMARY_CTOR.sub("", _CS_OWN_GENERICS.sub("", head))  # genéricos propios y constructor primario
        offset = len(head) - len(trimmed)
        head = trimmed
        colon = head.find(":")
        if colon >= 0 and kind != "enum":
            base_line = pos.of(head_start + offset + colon)
            for b in split_top_level(head[colon + 1:]):
                b = b.split("(", 1)[0].strip()             # record X(..) : Base(args)
                name = simple_name(b)
                if not name or not name[0].isalpha():
                    continue
                decl.bases.append((name, base_line))
                if name in CS_HANDLER_IFACES:
                    args = generic_args(b)
                    if args:
                        decl.handles.append((simple_name(args[0]), base_line))
        facts.types.append(decl)
    skip = _CS_KEYWORDS | set(CS_HANDLER_IFACES)
    _collect_uses(lines, facts.types, _IDENT_UPPER, skip)
    return facts


# --------------------------------------------------------------------------- #
# TypeScript / JavaScript
# --------------------------------------------------------------------------- #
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


def extract_typescript(path: str, text: str, is_test: bool = False) -> FileFacts:
    facts = FileFacts(path=path, lang="typescript", is_test=is_test)
    for m in _TS_GQL.finditer(text):                      # operaciones GraphQL embebidas
        ops = _graphql_operations(m.group("body"), _line_of(text, m.start("body")) - 1)
        facts.operations.extend(ops)
    clean = strip_noise(text)
    lines = clean.splitlines()
    for m in _TS_IMPORT.finditer(text):                   # sobre el texto original: los módulos son cadenas
        mod = m.group("mod") or m.group("bare")
        names = _ts_imported_names(m.group("what") or "") if m.group("mod") else []
        facts.imports.append((mod, names, _line_of(text, m.start())))
    for m in _TS_TYPE.finditer(clean):
        decl = TypeDecl(name=m.group("name"), kind=m.group("kind"), line=_line_of(clean, m.start("name")))
        head = m.group("head")
        for kw in ("extends", "implements"):
            km = re.search(rf"\b{kw}\b([^{{]*?)(?=\bimplements\b|$)", head)
            if km:
                for b in split_top_level(km.group(1)):
                    name = simple_name(b)
                    if name:
                        decl.bases.append((name, decl.line))
        facts.types.append(decl)
    imported = {n for _, names, _ in facts.imports for n in names}
    declared = {d.name for d in facts.types}
    wanted = imported | declared
    for d, start, end in _regions(facts.types, len(lines)):
        for n in range(start, end + 1):
            for m in _IDENT_ANY.finditer(lines[n - 1]):
                name = m.group(1)
                if name in wanted and name != d.name and name not in d.uses:
                    d.uses[name] = n
    return facts


# --------------------------------------------------------------------------- #
# GraphQL
# --------------------------------------------------------------------------- #
_GQL_DEF = re.compile(
    r"^[ \t]*(?:extend\s+)?(?P<kind>type|input|interface|enum|union|scalar)\s+(?P<name>[A-Za-z_]\w*)"
    r"(?P<head>[^{=\n]*)(?P<open>\{|=)?", re.M)
_GQL_OP = re.compile(r"\b(?P<op>query|mutation|subscription)\b\s*(?P<name>[A-Za-z_]\w*)?[^{]*\{", re.M)
_GQL_SCALARS = {"String", "Int", "Float", "Boolean", "ID"}
# Campo: nombre, argumentos opcionales (se consumen enteros) y tipo; vale con varios campos por línea.
_GQL_FIELD = re.compile(r"(?<![\w$])([A-Za-z_]\w*)\s*(?:\([^)]*\))?\s*:\s*\[?\s*([A-Za-z_]\w*)")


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


def _graphql_operations(text: str, line_offset: int = 0) -> list[tuple[str, list[str], int]]:
    """(operación, campos raíz, línea) de documentos GraphQL (query/mutation/subscription)."""
    out = []
    for m in _GQL_OP.finditer(text):
        open_pos = m.end() - 1
        close = _matching_brace(text, open_pos)
        body = text[open_pos + 1:close]
        fields, depth = [], 0
        for tok in re.finditer(r"[{}]|([A-Za-z_]\w*)\s*(?=[({:\s])", body):
            if tok.group(0) == "{":
                depth += 1
            elif tok.group(0) == "}":
                depth -= 1
            elif depth == 0 and tok.group(1):
                name = tok.group(1)
                # 'alias: campo' -> el campo es el que va tras ':'
                after = body[tok.end():tok.end() + 1]
                if after == ":":
                    continue
                if name not in fields and name not in ("on", "fragment"):
                    fields.append(name)
        out.append((m.group("op"), fields, line_offset + _line_of(text, m.start())))
    return out


def extract_graphql(path: str, text: str, is_test: bool = False) -> FileFacts:
    facts = FileFacts(path=path, lang="graphql", is_test=is_test)
    clean = re.sub(r"#.*?$", lambda m: " " * len(m.group(0)), text, flags=re.M)
    lines = clean.splitlines()
    for m in _GQL_DEF.finditer(clean):
        decl = TypeDecl(name=m.group("name"), kind=m.group("kind"), line=_line_of(clean, m.start("name")))
        head = m.group("head") or ""
        im = re.search(r"\bimplements\b(.*)", head)
        if im:
            for b in re.split(r"[&,\s]+", im.group(1)):
                if b:
                    decl.bases.append((b, decl.line))
        if m.group("open") == "{":
            close = _matching_brace(clean, m.end() - 1)
            body = clean[m.end():close]
            for fm in _GQL_FIELD.finditer(body):
                ln = _line_of(clean, m.end() + fm.start(1))
                tname = fm.group(2)
                if tname not in _GQL_SCALARS and tname not in decl.uses:
                    decl.uses[tname] = ln
                if decl.name in ("Query", "Mutation", "Subscription"):
                    facts.root_fields.append((decl.name, fm.group(1), ln))
        elif m.group("open") == "=":                       # union X = A | B
            tail = clean[m.end():].split("\n", 1)[0]
            for b in re.split(r"[|\s]+", tail):
                if b and b not in decl.uses:
                    decl.uses[b] = decl.line
        facts.types.append(decl)
    facts.operations = _graphql_operations(clean)
    del lines
    return facts


def extract(path: str, text: str, is_test: bool = False) -> FileFacts | None:
    low = path.lower()
    if low.endswith(".cs"):
        return extract_csharp(path, text, is_test)
    if low.endswith((".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs")):
        return extract_typescript(path, text, is_test)
    if low.endswith((".graphql", ".gql")):
        return extract_graphql(path, text, is_test)
    return None
