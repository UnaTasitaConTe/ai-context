"""Memory Engine (Fase 4): memorias con aprobación humana firmada, versiones y auditoría.

No implementa indexación ni el ledger, y no depende del transporte MCP (docs/rules.md).
"""
from .engine import DATA_NOTICE, GLOBAL_SCOPE, KINDS, MemoryEngine, MemoryEngineError

__all__ = ["DATA_NOTICE", "GLOBAL_SCOPE", "KINDS", "MemoryEngine", "MemoryEngineError"]
