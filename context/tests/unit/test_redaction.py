"""Pruebas de shared.redaction (Fase 3, decisión D2)."""
import pytest

from shared.redaction import redact


@pytest.mark.parametrize("texto,secreto", [
    ("Authorization: Bearer eyAbc123456789.def", "eyAbc123456789"),
    ("Authorization: Basic dXNlcjpwYXNzd29yZA==", "dXNlcjpwYXNzd29yZA"),
    ("password=hunter2;user=x", "hunter2"),
    ('{"client_secret": "abc def"}', "abc def"),
    ("Pwd='p@ss w0rd'", "p@ss w0rd"),
    ("API_KEY: zz-123456", "zz-123456"),
    ("Server=db;Database=x;User Id=sa;Password=Sup3r!;", "Sup3r!"),
    ("DefaultEndpointsProtocol=https;AccountKey=QUJDREVGRw==;EndpointSuffix=x", "QUJDREVGRw=="),
    ("postgres://app:s3cr3t@db:5432/fvp", "s3cr3t"),
    ("-----BEGIN RSA PRIVATE KEY-----\nMIIEow\nabc\n-----END RSA PRIVATE KEY-----", "MIIEow"),
    ("token AKIAABCDEFGHIJKLMNOP usado", "AKIAABCDEFGHIJKLMNOP"),
    ("ghp_" + "a" * 36, "a" * 36),
    ("clave sk-ant-api03-" + "b" * 30, "b" * 30),
    ("xoxb-1234567890-abcdef", "xoxb-1234567890"),
    ("jwt eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0In0.c2lnbmF0dXJlX3Rlc3Q", "c2lnbmF0dXJlX3Rlc3Q"),
])
def test_redacta_secretos_conocidos(texto, secreto):
    out = redact(texto)
    assert secreto not in out
    assert "[REDACTADO" in out


@pytest.mark.parametrize("texto", [
    "Se indexaron 120 archivos en 3,2 s.",
    "SELECT * FROM afiliados WHERE id = 3",
    "El token de cancelación se propaga al handler.",
    "",
    None,
])
def test_no_altera_texto_sin_secretos(texto):
    assert redact(texto) == texto
