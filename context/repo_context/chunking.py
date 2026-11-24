"""Partición de archivos en fragmentos (chunks) con metadatos (Fase 10: sale de core.py).

- Por símbolo: C# (clase/método), TS/JS, Python y GraphQL SDL; por encabezado: Markdown.
- El resto, en bloques de `CHUNK_LINES` líneas con `OVERLAP` de solapamiento.
- Un símbolo de más de `MAX_SYMBOL_LINES` se parte en sub-bloques con el mismo nombre.

Cada reconocedor devuelve marcas `(línea, kind, nombre)`; `_ranges_from_marks` las
convierte en rangos (lo previo al primer símbolo es el chunk 'header').
"""
from __future__ import annotations

import hashlib
import re
from pathlib import Path

from .tokens import is_test_path

CHUNK_LINES, OVERLAP = 100, 10
MAX_SYMBOL_LINES = 160

LANG_BY_EXT = {
    ".cs": "csharp", ".csproj": "xml", ".sln": "sln",
    ".fs": "fsharp", ".fsproj": "xml", ".vb": "vbnet",
    ".ts": "typescript", ".tsx": "tsx", ".mts": "typescript", ".cts": "typescript",
    ".js": "javascript", ".jsx": "jsx", ".mjs": "javascript", ".cjs": "javascript",
    ".vue": "vue", ".svelte": "svelte", ".astro": "astro",
    ".css": "css", ".scss": "scss", ".sass": "sass", ".less": "less", ".html": "html",
    ".py": "python", ".pyi": "python", ".go": "go", ".rs": "rust",
    ".java": "java", ".kt": "kotlin", ".kts": "kotlin", ".scala": "scala",
    ".rb": "ruby", ".php": "php", ".swift": "swift",
    ".c": "c", ".h": "c", ".cpp": "cpp", ".cc": "cpp", ".hpp": "cpp",
    ".m": "objc", ".mm": "objc", ".lua": "lua", ".dart": "dart",
    ".ex": "elixir", ".exs": "elixir", ".clj": "clojure", ".cljs": "clojure",
    ".r": "r", ".jl": "julia", ".groovy": "groovy",
    ".graphql": "graphql", ".gql": "graphql", ".sql": "sql", ".proto": "protobuf",
    ".json": "json", ".yml": "yaml", ".yaml": "yaml", ".xml": "xml", ".props": "xml",
    ".targets": "xml", ".config": "xml", ".toml": "toml", ".ini": "ini",
    ".tf": "terraform", ".tfvars": "terraform", ".dockerfile": "dockerfile",
    ".gradle": "gradle", ".cmake": "cmake", ".mk": "makefile",
    ".ps1": "powershell", ".psm1": "powershell", ".sh": "shell", ".bash": "shell",
    ".zsh": "shell", ".bat": "batch", ".cmd": "batch",
    ".md": "markdown", ".mdx": "markdown", ".rst": "rst", ".txt": "text", ".adoc": "asciidoc",
}


# --------------------------------------------------------------------------- #
# Reconocedores de símbolos (léxicos, no parsers)
# --------------------------------------------------------------------------- #
# C# (y afines con llaves).
_CSHARP_SYMBOL_RE = re.compile(
    r"^\s*(?:\[[^\]]*\]\s*)*"
    r"(?:public|private|protected|internal|static|sealed|abstract|partial|async|override|virtual|readonly|const|\s)*"
    r"(?:(?P<kind>class|interface|record|struct|enum)\s+(?P<tname>[A-Za-z_]\w*)"
    r"|(?P<rettype>[A-Za-z_][\w<>,\[\]\.\? ]*?)\s+(?P<mname>[A-Za-z_]\w*)\s*(?:<[^>]*>)?\s*\()",
)
_CSHARP_NOT_METHODS = ("if", "for", "foreach", "while", "switch", "catch", "using", "lock", "return")


def _csharp_symbol(line):
    """Devuelve (kind, name) si la línea define un símbolo C#, o None."""
    m = _CSHARP_SYMBOL_RE.match(line)
    if not m:
        return None
    if m.group("tname"):
        return (m.group("kind"), m.group("tname"))
    name = m.group("mname")
    if name in _CSHARP_NOT_METHODS:
        return None
    return ("method", name)


# TS/JS: class/interface/enum/type, function (incl. export/async) y const/let/var
# asignados a una función o arrow function (patrón muy común en React/Node).
_TSJS_SYMBOL_RE = re.compile(
    r"^\s*(?:export\s+)?(?:default\s+)?(?:declare\s+)?(?:abstract\s+)?"
    r"(?:(?P<kind>class|interface|enum|namespace|module)\s+(?P<tname>[A-Za-z_$][\w$]*)"
    r"|type\s+(?P<alias>[A-Za-z_$][\w$]*)\s*="
    r"|(?:async\s+)?function\s*\*?\s*(?P<fname>[A-Za-z_$][\w$]*)\s*[<(]"
    r"|(?:const|let|var)\s+(?P<vname>[A-Za-z_$][\w$]*)\s*(?::[^=]+)?=\s*(?:async\s*)?(?:function|\([^)]*\)\s*(?::[^=]+)?=>|[A-Za-z_$][\w$]*\s*=>|<))"
)


def _tsjs_symbol(line):
    """Devuelve (kind, name) si la línea define un símbolo TS/JS, o None."""
    m = _TSJS_SYMBOL_RE.match(line)
    if not m:
        return None
    if m.group("tname"):
        return (m.group("kind"), m.group("tname"))
    if m.group("alias"):
        return ("type", m.group("alias"))
    if m.group("fname"):
        return ("function", m.group("fname"))
    if m.group("vname"):
        return ("function", m.group("vname"))
    return None


# Python: class/def (incl. async def) a 0 o 4 espacios, para capturar métodos de
# clase como símbolos propios sin fragmentar en exceso con closures profundas.
_PY_SYMBOL_RE = re.compile(
    r"^(?P<indent>[ \t]*)(?:async\s+)?(?P<kind>class|def)\s+(?P<name>[A-Za-z_]\w*)"
)


def _py_symbol(line):
    m = _PY_SYMBOL_RE.match(line)
    if not m:
        return None
    indent = len(m.group("indent").replace("\t", "    "))
    if indent > 4:
        return None
    if m.group("kind") == "class":
        return ("class", m.group("name"))
    # def a nivel de módulo -> function; def indentado (en clase) -> method.
    return ("function" if indent == 0 else "method", m.group("name"))


# GraphQL SDL: definiciones de nivel superior.
_GRAPHQL_SYMBOL_RE = re.compile(
    r"^\s*(?:extend\s+)?(?P<kind>type|input|interface|enum|union|scalar|schema)\s+(?P<name>[A-Za-z_]\w*)"
)


def _graphql_symbol(line):
    m = _GRAPHQL_SYMBOL_RE.match(line)
    return (m.group("kind"), m.group("name")) if m else None


_MD_HEADING_RE = re.compile(r"^ {0,3}(#{1,6})\s+(.+?)\s*#*\s*$")


def _markdown_marks(lines):
    """Marcas por encabezado `#`..`######`, ignorando bloques de código cercados."""
    marks = []
    in_fence = False
    for idx, line in enumerate(lines):
        stripped = line.lstrip()
        if stripped.startswith("```") or stripped.startswith("~~~"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        m = _MD_HEADING_RE.match(line)
        if m:
            marks.append((idx, "section", m.group(2)[:120]))
    return marks


def _line_marks(lines, recognizer):
    marks = []
    for idx, line in enumerate(lines):
        sym = recognizer(line)
        if sym:
            marks.append((idx, sym[0], sym[1]))
    return marks


# --------------------------------------------------------------------------- #
# Rangos
# --------------------------------------------------------------------------- #
def _split_block(lines, start, end):
    """Parte un rango de líneas en sub-bloques de tamaño acotado."""
    blocks = []
    i = start
    while i < end:
        j = min(i + MAX_SYMBOL_LINES, end)
        blocks.append((i, j))
        if j == end:
            break
        i = j - OVERLAP
    return blocks


def _ranges_from_marks(lines, marks):
    """Rangos [(start, end, kind, symbol)] desde las marcas; None si no hay ninguna
    (se usa entonces la partición por bloques)."""
    if not marks:
        return None
    ranges = []
    first = marks[0][0]
    if first > 0:
        ranges.append((0, first, "header", None))
    for pos, (line_idx, kind, name) in enumerate(marks):
        end = marks[pos + 1][0] if pos + 1 < len(marks) else len(lines)
        for s, e in _split_block(lines, line_idx, end):
            ranges.append((s, e, kind, name))
    return ranges


def _block_ranges(lines):
    ranges = []
    start = 0
    while start < len(lines):
        end = min(start + CHUNK_LINES, len(lines))
        ranges.append((start, end, "block", None))
        if end == len(lines):
            break
        start = end - OVERLAP
    return ranges


_RECOGNIZERS = {".cs": _csharp_symbol, ".graphql": _graphql_symbol, ".gql": _graphql_symbol}
_RECOGNIZERS.update({ext: _tsjs_symbol for ext in (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".mts", ".cts")})
_RECOGNIZERS.update({ext: _py_symbol for ext in (".py", ".pyi")})
_MD_EXTS = {".md", ".mdx"}


def _symbol_ranges(suffix, lines):
    if suffix in _MD_EXTS:
        return _ranges_from_marks(lines, _markdown_marks(lines))
    recognizer = _RECOGNIZERS.get(suffix)
    return _ranges_from_marks(lines, _line_marks(lines, recognizer)) if recognizer else None


def make_chunks(path, text):
    """Genera chunks con metadatos. Usa partición por símbolo para C#,
    GraphQL, TS/JS y Python; por encabezado para Markdown; bloques con
    solapamiento para el resto."""
    suffix = Path(path).suffix.lower()
    lang = LANG_BY_EXT.get(suffix, "text")
    is_test = is_test_path(path)
    lines = text.splitlines()
    ranges = _symbol_ranges(suffix, lines) or _block_ranges(lines)

    result = []
    for start, end, kind, symbol in ranges:
        body = "\n".join(lines[start:end]).strip()
        if not body:
            continue
        cid = hashlib.sha256(f"{path}:{start}:{body}".encode()).hexdigest()[:32]
        result.append({
            "id": cid,
            "path": path,
            "start_line": start + 1,
            "end_line": end,
            "text": body,
            "lang": lang,
            "kind": kind,
            "symbol": symbol,
            "is_test": is_test,
        })
    return result
