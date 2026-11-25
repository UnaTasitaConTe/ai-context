"""Utilidades léxicas compartidas por los extractores."""
from __future__ import annotations

import bisect
import re

from .model import TypeDecl

_LINE_COMMENT = re.compile(r"//.*?$", re.M)
_BLOCK_COMMENT = re.compile(r"/\*.*?\*/", re.S)
_STRING = re.compile(r'@?"(?:[^"\\\n]|\\.)*"|\'(?:[^\'\\\n]|\\.)*\'')
IDENT_UPPER = re.compile(r"\b([A-Z][A-Za-z0-9_]*)\b")
IDENT_ANY = re.compile(r"\b([A-Za-z_$][\w$]*)\b")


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


def line_of(text: str, pos: int) -> int:
    return text.count("\n", 0, pos) + 1


class Lines:
    """Número de línea por posición con búsqueda binaria (evita contar desde 0 cada vez)."""

    def __init__(self, text: str):
        self._bisect = bisect.bisect_right
        self._starts = [i for i, ch in enumerate(text) if ch == "\n"]

    def of(self, pos: int) -> int:
        return self._bisect(self._starts, pos - 1) + 1 if pos > 0 else 1


def regions(decls: list[TypeDecl], total_lines: int) -> list[tuple[TypeDecl, int, int]]:
    """Cada tipo abarca desde su declaración hasta la siguiente (aproximación por regex)."""
    out = []
    ordered = sorted(decls, key=lambda d: d.line)
    for i, d in enumerate(ordered):
        end = ordered[i + 1].line - 1 if i + 1 < len(ordered) else total_lines
        out.append((d, d.line, end))
    return out


def collect_uses(lines: list[str], decls: list[TypeDecl], pattern: re.Pattern, accept) -> None:
    """Anota en cada tipo los identificadores de `pattern` que `accept(nombre, tipo)` admita."""
    for d, start, end in regions(decls, len(lines)):
        for n in range(start, end + 1):
            for m in pattern.finditer(lines[n - 1]):
                name = m.group(1)
                if name not in d.uses and accept(name, d):
                    d.uses[name] = n
