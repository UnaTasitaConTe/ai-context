import fnmatch
import re

import pytest

from repo_context import paths as core

DOMINIOS = ("ledger", "memory", "graph", "invalidation")
RAIZ_X = r"C:\REPOSITORIOS\X"


def test_repo_id_es_hex_de_16():
    assert re.fullmatch(r"[0-9a-f]{16}", core.repo_id(r"C:\REPOSITORIOS\FVP\Backend"))


@pytest.mark.parametrize("variante", [
    r"c:\repositorios\fvp\backend",
    "C:/REPOSITORIOS/FVP/Backend",
    "c:/repositorios/FVP/BACKEND",
    "C:\\REPOSITORIOS\\FVP\\Backend\\",
])
def test_repo_id_es_independiente_de_formato_y_mayusculas(variante):
    assert core.repo_id(variante) == core.repo_id(r"C:\REPOSITORIOS\FVP\Backend")


def test_repo_id_distingue_raices():
    assert core.repo_id(r"C:\REPOSITORIOS\A") != core.repo_id(r"C:\REPOSITORIOS\B")


def test_canonical_root_normaliza_separadores():
    assert core.canonical_root("C:/X/y") == "C:\\X\\y"


def test_path_hash_ignora_mayusculas_y_tiene_24():
    assert core.path_hash("A/B.cs") == core.path_hash("a/b.cs")
    assert len(core.path_hash("A/B.cs")) == 24


@pytest.mark.parametrize("dominio", DOMINIOS)
def test_clear_no_alcanza_los_dominios_nuevos(dominio):
    """El patron que usa clear() es `<PREFIX>:<repo_id>:*`.

    Los dominios nuevos (repoctx:<dominio>:v1:*) no pueden casar con el.
    """
    base = f"{core.PREFIX}:{core.repo_id(RAIZ_X)}:"
    clave = f"repoctx:{dominio}:v1:lease:abc"
    assert not fnmatch.fnmatchcase(clave, base + "*")
    assert not clave.startswith(f"{core.PREFIX}:")


def test_clear_alcanza_las_claves_del_propio_repo():
    base = f"{core.PREFIX}:{core.repo_id(RAIZ_X)}:"
    assert fnmatch.fnmatchcase(base + "chunk:abc", base + "*")
