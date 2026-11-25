"""Extracción de hechos por archivo para el Graph Engine (Fase 6).

Reconocedores léxicos (regex), no compiladores: lo mismo que usa el indexador. Cada
extractor recibe el texto de un archivo y devuelve hechos con la línea (1-based) donde
aparecen. La resolución de nombres entre archivos se hace en `build.py`.

Para añadir un lenguaje: crear un módulo con `EXTENSIONS` y una función
`extract_<lenguaje>(path, text, is_test)`, y registrarlo en `_REGISTRY`.
"""
from __future__ import annotations

import functools
import hashlib
from pathlib import Path
from typing import Callable

from . import csharp, graphql, typescript
from .common import generic_args, simple_name, split_top_level, strip_noise
from .csharp import extract_csharp
from .graphql import extract_graphql
from .model import CS_HANDLER_IFACES, FileFacts, TypeDecl
from .typescript import extract_typescript

Extractor = Callable[[str, str, bool], FileFacts]

_REGISTRY: tuple[tuple[tuple[str, ...], Extractor], ...] = (
    (csharp.EXTENSIONS, extract_csharp),
    (typescript.EXTENSIONS, extract_typescript),
    (graphql.EXTENSIONS, extract_graphql),
)
_BY_EXTENSION: dict[str, Extractor] = {ext: fn for exts, fn in _REGISTRY for ext in exts}

__all__ = ["CS_HANDLER_IFACES", "FileFacts", "TypeDecl", "extract", "extract_csharp", "extract_graphql",
           "extract_typescript", "extractor_version", "generic_args", "simple_name", "split_top_level",
           "strip_noise"]


@functools.cache
def extractor_version() -> str:
    """Huella del código de los extractores: si cambia, los hechos en caché dejan de valer."""
    digest = hashlib.sha256()
    for source in sorted(Path(__file__).parent.glob("*.py")):
        digest.update(source.read_bytes())
    return digest.hexdigest()[:12]


def extract(path: str, text: str, is_test: bool = False) -> FileFacts | None:
    low = path.lower()
    extractor = _BY_EXTENSION.get("." + low.rsplit(".", 1)[-1] if "." in low else "")
    return extractor(path, text, is_test) if extractor else None
