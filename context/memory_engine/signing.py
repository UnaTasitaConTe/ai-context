"""Firmas ECDSA P-256 de las aprobaciones (Fase 4).

La clave privada vive en el host (CNG, no exportable, con contraseña) y firma con
`ECDsaCng.SignData`, que produce r||s de 64 bytes. Aquí solo se verifica: el servicio
nunca tiene la clave privada.
"""
from __future__ import annotations

import hashlib
import json
import re

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature

_HEX64 = re.compile(r"^[0-9a-f]{64}$")


def canonical(obj) -> str:
    """JSON canónico en ASCII: el mismo texto en Python, en `docker exec` y en PowerShell."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def is_hex64(value) -> bool:
    return isinstance(value, str) and bool(_HEX64.match(value))


def public_key(x_hex: str, y_hex: str) -> ec.EllipticCurvePublicKey:
    """Clave pública desde las coordenadas; falla si el punto no está en la curva."""
    if not (is_hex64(x_hex) and is_hex64(y_hex)):
        raise ValueError("Coordenadas de la clave pública inválidas (64 hex cada una).")
    return ec.EllipticCurvePublicNumbers(int(x_hex, 16), int(y_hex, 16), ec.SECP256R1()).public_key()


def key_id(x_hex: str, y_hex: str) -> str:
    """Huella de la clave: SHA-256 del punto sin comprimir (04 || X || Y)."""
    return hashlib.sha256(bytes.fromhex("04" + x_hex + y_hex)).hexdigest()


def verify(x_hex: str, y_hex: str, payload: bytes, signature_hex: str) -> bool:
    """Verifica una firma r||s (128 hex) sobre los bytes exactos del payload."""
    try:
        raw = bytes.fromhex(signature_hex)
    except (TypeError, ValueError):
        return False
    if len(raw) != 64:
        return False
    der = encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big"))
    try:
        public_key(x_hex, y_hex).verify(der, payload, ec.ECDSA(hashes.SHA256()))
        return True
    except (InvalidSignature, ValueError):
        return False
