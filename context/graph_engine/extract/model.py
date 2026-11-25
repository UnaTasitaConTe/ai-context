"""Modelo de hechos que producen los extractores (Fase 6)."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field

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

    @classmethod
    def from_dict(cls, d: dict) -> "TypeDecl":
        """Inversa de `dataclasses.asdict` tras pasar por JSON (las tuplas vuelven como listas)."""
        return cls(name=d["name"], kind=d["kind"], line=d["line"],
                   bases=[tuple(b) for b in d["bases"]], handles=[tuple(h) for h in d["handles"]],
                   uses=dict(d["uses"]))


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

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "FileFacts":
        """Inversa de `to_dict` tras pasar por JSON: el resultado es igual a los hechos originales."""
        return cls(path=d["path"], lang=d["lang"], is_test=d["is_test"],
                   namespaces=list(d["namespaces"]), usings=list(d["usings"]),
                   imports=[(mod, list(names), line) for mod, names, line in d["imports"]],
                   types=[TypeDecl.from_dict(t) for t in d["types"]],
                   operations=[(op, list(fields), line) for op, fields, line in d["operations"]],
                   root_fields=[tuple(r) for r in d["root_fields"]])
