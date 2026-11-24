"""Graph Engine (Fase 6): relaciones del código con evidencia y análisis de impacto.

Se deriva del índice del Repository Context (no lo duplica). No depende de Valkey ni de MCP:
el índice y la proyección llegan inyectados (docs/rules.md).
"""
from .build import EDGE_TYPES
from .engine import APPROX_NOTICE, GraphEngine, GraphError

__all__ = ["APPROX_NOTICE", "EDGE_TYPES", "GraphEngine", "GraphError"]
