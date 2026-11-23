"""Invalidation Engine (Fase 5): detecta conocimiento desactualizado por cambios en el código.

No depende de Valkey ni del transporte MCP: el índice llega como `IndexReader` (docs/rules.md).
"""
from .engine import (STATES, Binder, IndexReader, InvalidationEngine, InvalidationError, memory_subject,
                     normalize_path)

__all__ = ["STATES", "Binder", "IndexReader", "InvalidationEngine", "InvalidationError", "memory_subject",
           "normalize_path"]
