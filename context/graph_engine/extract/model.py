"""Modelo de hechos que producen los extractores (Fase 6)."""
from __future__ import annotations

from dataclasses import dataclass, field

CS_HANDLER_IFACES = {"ICommandHandler", "IQueryHandler", "IRequestHandler", "INotificationHandler",
                     "IStreamRequestHandler"}


@dataclass
class TypeDecl:
    name: str
    kind: str                      # class, interface, record, struct, enum, type, input, union, scalar
    line: int
    bases: list[tuple[str, int]] = field(default_factory=list)      # (nombre simple, línea)
    handles: list[tuple[str, int]] = field(default_factory=list)    # (comando/consulta, línea)
    uses: dict[str, int] = field(default_factory=dict)              # nombre -> primera línea


@dataclass
class FileFacts:
    path: str
    lang: str
    is_test: bool = False
    namespaces: list[str] = field(default_factory=list)
    usings: list[str] = field(default_factory=list)                 # C#: namespaces importados
    imports: list[tuple[str, list[str], int]] = field(default_factory=list)  # TS: (módulo, nombres, línea)
    types: list[TypeDecl] = field(default_factory=list)
    operations: list[tuple[str, list[str], int]] = field(default_factory=list)  # GraphQL: (op, campos raíz, línea)
    root_fields: list[tuple[str, str, int]] = field(default_factory=list)       # GraphQL: (Query/Mutation, campo, línea)
