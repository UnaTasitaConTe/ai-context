import pytest

from repo_context.indexer import safe_text


@pytest.mark.parametrize("text,secreto", [
    ('password = "abc123"', "abc123"),
    ("api_key: 'sekret-value'", "sekret-value"),
    ("client_secret=Zm9vYmFyYmF6", "Zm9vYmFyYmF6"),
    ("Authorization: Bearer abc.def-ghi123", "abc.def-ghi123"),
    ("AccountKey=abc123XYZ==;", "abc123XYZ"),
    ("SharedAccessKey=k3yV4lue", "k3yV4lue"),
    ("AZURE_CLIENT_ID=00000000-aaaa-bbbb", "00000000-aaaa-bbbb"),
])
def test_redacta_credenciales(text, secreto):
    out = safe_text(text)
    assert secreto not in out
    assert "[REDACTED" in out


def test_redacta_jwt():
    jwt = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.abcdefghijklmnop"
    out = safe_text(f"token_value {jwt}")
    assert jwt not in out
    assert "[REDACTED JWT]" in out


def test_redacta_clave_aws():
    out = safe_text("id AKIAIOSFODNN7EXAMPLE fin")
    assert "AKIAIOSFODNN7EXAMPLE" not in out
    assert "[REDACTED AWS KEY]" in out


def test_redacta_bloque_pem():
    pem = (
        "-----BEGIN RSA PRIVATE KEY-----\n"
        "MIIEowIBAAKCAQEA\nabcdef\n"
        "-----END RSA PRIVATE KEY-----"
    )
    out = safe_text(f"antes\n{pem}\ndespues")
    assert "MIIEowIBAAKCAQEA" not in out
    assert "[REDACTED PRIVATE KEY]" in out
    assert "antes" in out and "despues" in out


@pytest.mark.parametrize("code", [
    "token = GetToken();",
    "public static void Main()",
    "var total = items.Sum(x => x.Amount);",
])
def test_no_destruye_codigo_legitimo(code):
    assert safe_text(code) == code
