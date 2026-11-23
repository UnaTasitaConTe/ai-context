"""Execution Ledger (Fase 3): historial persistente e idempotencia de operaciones.

No implementa indexación ni memorias, y no depende del transporte MCP (docs/rules.md).
"""
from .ledger import CLASSES, STATES, Ledger, LedgerError, request_hash

__all__ = ["CLASSES", "STATES", "Ledger", "LedgerError", "request_hash"]
