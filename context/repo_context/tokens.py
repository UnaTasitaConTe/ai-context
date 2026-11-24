"""Tokenización para indexar y buscar (Fase 10: sale de core.py).

Pliega tildes ('validación' = 'validacion') y parte identificadores camelCase/PascalCase
('YieldAmount' -> yield, amount). Incluye las palabras vacías y la detección de archivos
de prueba que usa el ranking.
"""
from __future__ import annotations

import os
import re
import unicodedata

# Tokens muy frecuentes en C#/ruido que no aportan a la discriminación léxica.
STOPWORDS = {
    "the", "and", "for", "that", "this", "with", "var", "new", "public",
    "private", "protected", "internal", "static", "return", "using", "namespace",
    "class", "void", "async", "await", "string", "int", "bool", "task",
    "get", "set", "value", "null", "true", "false",
    # Palabras funcionales de consultas en español (plegadas, sin tilde) e inglés:
    # no discriminan y agrandan el conjunto de candidatos sin aportar.
    "de", "del", "la", "las", "el", "los", "un", "una", "unos", "unas", "al", "lo",
    "en", "con", "por", "para", "que", "se", "su", "sus", "como", "cual", "cuales",
    "es", "son", "sobre", "entre", "desde", "hay", "esta", "este", "esto", "ese",
    "esa", "mas", "sin", "ser", "donde", "cuando", "quien", "ya", "le", "les",
    "how", "what", "where", "does", "are", "is", "of", "to", "in", "on",
}

TEST_QUERY_TERMS = {"test", "tests", "prueba", "pruebas", "unittest", "unittests", "mock", "spec"}
TEST_PENALTY = float(os.getenv("REPO_CONTEXT_TEST_PENALTY", "0.6"))

_TOKEN_RE = re.compile(r"[\wÁÉÍÓÚÜÑáéíóúüñ]+")
# camelCase / PascalCase -> subtokens (YieldAmount -> yield, amount)
_CAMEL_RE = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|[0-9]+")

_TOKSET_CACHE: dict[str, frozenset] = {}


def tokenize(text, min_len=2):
    """Tokeniza texto sin tildes y partiendo identificadores camelCase/PascalCase.

    Las tildes se pliegan para que 'validacion' y 'validación' coincidan; el
    partido camelCase se hace sobre el texto ya plegado, de modo que una palabra
    con tilde no genere fragmentos basura ('validaci')."""
    out = []
    for raw in _TOKEN_RE.findall(text):
        base = raw if raw.isascii() else "".join(
            ch for ch in unicodedata.normalize("NFD", raw) if unicodedata.category(ch) != "Mn")
        low = base.lower()
        if len(low) >= min_len:
            out.append(low)
        if base != low:  # contiene mayúsculas: posible camelCase
            for part in _CAMEL_RE.findall(base):
                p = part.lower()
                if len(p) >= min_len and p != low:
                    out.append(p)
    return out


def tokset(text):
    """Tokens (plegados, con subtokens camelCase) de una ruta o símbolo. Se
    cachea porque las rutas se repiten en miles de chunks."""
    hit = _TOKSET_CACHE.get(text)
    if hit is None:
        if len(_TOKSET_CACHE) > 200_000:
            _TOKSET_CACHE.clear()
        hit = _TOKSET_CACHE[text] = frozenset(tokenize(text))
    return hit


def term_in(toks, term):
    """Coincidencia por token completo (no por subcadena: 'mo' no debe casar
    con 'Modules'), tolerando plural simple ('portfolio' ~ 'portfolios')."""
    return term in toks or (term + "s") in toks or (term.endswith("s") and term[:-1] in toks)


def fold(text):
    """Minúsculas sin tildes ('Validación' -> 'validacion'). Atajo para ASCII."""
    if text.isascii():
        return text.lower()
    decomposed = unicodedata.normalize("NFD", text.lower())
    return "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")


def is_test_path(path):
    low = path.lower()
    return (
        "/test/" in low or "/tests/" in low
        or low.endswith("tests.cs") or low.endswith("test.cs")
        or ".test." in low or ".spec." in low
    )
