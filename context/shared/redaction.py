"""Redacción mínima de secretos antes de persistir texto libre (Fase 3, decisión D2).

No es exhaustiva: reduce el riesgo de guardar credenciales que un cliente copie en un
resumen o un resultado. Los patrones se amplían aquí, en un solo lugar.
"""
from __future__ import annotations

import re

MARK = "[REDACTADO]"

_KEY_NAMES = (
    r"password|passwd|pwd|secret|client[_-]?secret|token|access[_-]?token|refresh[_-]?token|"
    r"auth[_-]?token|api[_-]?key|access[_-]?key|secret[_-]?key|private[_-]?key|"
    r"accountkey|sharedaccesskey|sharedaccesssignature"
)

# (patrón, reemplazo). El orden importa: primero los bloques completos.
_RULES: list[tuple[re.Pattern, str]] = [
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S),
     "[REDACTADO:clave-privada]"),
    (re.compile(r"\b([a-z][a-z0-9+.-]*://[^:/\s@]+):([^@\s/]+)@", re.I), rf"\1:{MARK}@"),
    (re.compile(r"\b(bearer|basic)\s+[A-Za-z0-9\-._~+/]{8,}=*", re.I), rf"\1 {MARK}"),
    (re.compile(rf"(\b(?:{_KEY_NAMES})\b[\"']?\s*[:=]\s*)(\"[^\"]*\"|'[^']*'|[^\s;,&\"'}}]+)", re.I),
     rf"\1{MARK}"),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"), MARK),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), MARK),
    (re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{22,})"), MARK),
    (re.compile(r"\bsk-(?:ant-)?[A-Za-z0-9_-]{20,}"), MARK),
    (re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}"), MARK),
]


def redact(text: str | None) -> str | None:
    """Devuelve el texto con los secretos reconocidos sustituidos por [REDACTADO]."""
    if not text:
        return text
    for pattern, repl in _RULES:
        text = pattern.sub(repl, text)
    return text
