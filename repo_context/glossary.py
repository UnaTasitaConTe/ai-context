"""Glosario español -> código para expandir consultas.

Las consultas de los desarrolladores suelen estar en español ("actualizar un
administrador") mientras los identificadores están en inglés (`Administrator`,
`UpdateAdministratorCommandHandler`). El BM25 es léxico, así que sin puente no
hay coincidencia. Este módulo añade, con peso reducido, los términos de código
equivalentes a las palabras de la consulta.

Datos: `glossary.json` (junto a este módulo) más un archivo opcional indicado por
`REPO_CONTEXT_GLOSSARY_FILE` cuyas claves pisan las del base.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

# Peso de un término expandido respecto a uno escrito por el usuario.
WEIGHT = float(os.getenv("REPO_CONTEXT_GLOSSARY_WEIGHT", "1.0"))
ENABLED = os.getenv("REPO_CONTEXT_GLOSSARY", "true").lower() in ("1", "true", "yes")
_MIN_STEM = 3

_stems: list[tuple[str, tuple[str, ...]]] | None = None


def _load() -> list[tuple[str, tuple[str, ...]]]:
    global _stems
    if _stems is not None:
        return _stems
    merged: dict[str, list[str]] = {}
    paths = [Path(__file__).with_name("glossary.json")]
    extra = os.getenv("REPO_CONTEXT_GLOSSARY_FILE")
    if extra:
        paths.append(Path(extra))
    for path in paths:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        for stem, targets in (data.get("stems") or {}).items():
            if isinstance(stem, str) and len(stem) >= _MIN_STEM and isinstance(targets, list):
                merged[stem.lower()] = [str(t).lower() for t in targets]
    # Raíz más larga primero: "valoracion" gana a "valor".
    _stems = sorted(((s, tuple(t)) for s, t in merged.items()),
                    key=lambda item: -len(item[0]))
    return _stems


def expand(terms) -> list[str]:
    """Términos de código equivalentes a `terms` (sin repetir los ya presentes)."""
    if not ENABLED:
        return []
    present = set(terms)
    out: list[str] = []
    stems = _load()
    for term in terms:
        for stem, targets in stems:
            if _matches(term, stem):
                for target in targets:
                    if target not in present and target not in out:
                        out.append(target)
                break
    return out


def _matches(term: str, stem: str) -> bool:
    # Raíces cortas (<5): solo palabra exacta o plural, para no capturar
    # términos de código ("rol" no debe casar con "rollback").
    if len(stem) < 5:
        return term in (stem, stem + "s", stem + "es")
    return term.startswith(stem)
