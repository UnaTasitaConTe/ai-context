"""Motores del servicio, creados la primera vez que se usan.

Devuelven None si el proceso no tiene base SQLite (host, stdio): las tools responden
entonces `unavailable`. Las pruebas sustituyen `_LEDGER`, `_MEMORY`, `_INVALIDATION` o
`_GRAPH` directamente.
"""
from __future__ import annotations

import threading

_LOCK = threading.RLock()
_LEDGER = None
_MEMORY = None
_INVALIDATION = None
_GRAPH = None


def _has_db() -> bool:
    from shared import config as shared_config
    return bool(shared_config.DB_PATH)


def ledger():
    global _LEDGER
    if not _has_db():
        return None
    with _LOCK:
        if _LEDGER is None:
            from execution_ledger import Ledger
            _LEDGER = Ledger()
    return _LEDGER


def memory():
    global _MEMORY
    if not _has_db():
        return None
    with _LOCK:
        if _MEMORY is None:
            from memory_engine import MemoryEngine
            _MEMORY = MemoryEngine()
    return _MEMORY


def invalidation():
    global _INVALIDATION
    if not _has_db():
        return None
    with _LOCK:
        if _INVALIDATION is None:
            from invalidation_engine import InvalidationEngine
            from ..index_reader import ValkeyIndexReader
            _INVALIDATION = InvalidationEngine(reader=ValkeyIndexReader())
    return _INVALIDATION


def graph():
    global _GRAPH
    if not _has_db():
        return None
    with _LOCK:
        if _GRAPH is None:
            from graph_engine import GraphEngine
            from ..graph_source import ValkeyFactsCache, ValkeyGraphProjection, ValkeyGraphSource
            _GRAPH = GraphEngine(source=ValkeyGraphSource(), projection=ValkeyGraphProjection(),
                                 facts_cache=ValkeyFactsCache())
    return _GRAPH


def with_freshness(memories: list[dict]) -> list[dict]:
    """Añade `freshness` (fresh, stale, unknown, unbound) y, si es stale, los archivos
    que cambiaron desde que se ligó la evidencia."""
    inv = invalidation()
    if inv is None or not memories:
        return memories
    from invalidation_engine import memory_subject
    subjects = [memory_subject(m["memory_id"], m["version"]) for m in memories]
    states = inv.evaluate(subjects)
    for m, s in zip(memories, subjects):
        m["freshness"] = states[s]["state"]
        if states[s]["reasons"]:
            m["stale_reasons"] = states[s]["reasons"]
    return memories
