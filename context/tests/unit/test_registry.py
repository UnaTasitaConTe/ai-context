import json
from pathlib import Path

import pytest

from repo_context import registry

RAIZ = r"C:\REPOSITORIOS"
BACKEND = r"C:\REPOSITORIOS\FVP\Backend"
SUB = r"C:\REPOSITORIOS\FVP\Backend\Sub"


@pytest.fixture
def reg(tmp_path, monkeypatch):
    archivo = tmp_path / "projects.json"
    data = {"repository_root": RAIZ, "projects": [
        {"id": "backend", "name": "Backend", "root": BACKEND, "enabled": True},
        {"id": "sub", "name": "Sub", "root": SUB, "enabled": True},
        {"id": "off", "name": "Off", "root": r"C:\REPOSITORIOS\Off", "enabled": False},
    ]}
    archivo.write_text(json.dumps(data), encoding="utf-8")
    monkeypatch.setattr(registry, "PROJECTS_FILE", archivo)
    monkeypatch.setattr(registry, "REPOSITORY_ROOT", Path(RAIZ))
    return archivo


@pytest.mark.parametrize("ruta,esperado", [
    (r"C:\REPOSITORIOS\X", True),
    ("c:/repositorios/x", True),
    (RAIZ, True),
    (r"D:\Otro", False),
    (r"C:\REPOSITORIOSX\a", False),
    (r"C:\Windows", False),
])
def test_is_within_root(reg, ruta, esperado):
    assert registry.is_within_root(ruta) is esperado


def test_find_for_workspace_coincidencia_exacta(reg):
    assert registry.find_for_workspace(BACKEND)["id"] == "backend"


def test_find_for_workspace_elige_el_ancestro_mas_especifico(reg):
    assert registry.find_for_workspace(SUB + r"\src\Deep")["id"] == "sub"
    assert registry.find_for_workspace(BACKEND + r"\src")["id"] == "backend"


def test_find_for_workspace_sin_coincidencia(reg):
    assert registry.find_for_workspace(r"C:\REPOSITORIOS\Desconocido") is None


def test_find_for_workspace_ignora_mayusculas(reg):
    assert registry.find_for_workspace("c:/repositorios/fvp/backend")["id"] == "backend"


def test_registro_inexistente_devuelve_vacio(tmp_path, monkeypatch):
    monkeypatch.setattr(registry, "PROJECTS_FILE", tmp_path / "no-existe.json")
    monkeypatch.setattr(registry, "REPOSITORY_ROOT", Path(RAIZ))
    assert registry.list_projects() == []


def test_registro_corrupto_devuelve_vacio(tmp_path, monkeypatch):
    archivo = tmp_path / "projects.json"
    archivo.write_text("{ no es json", encoding="utf-8")
    monkeypatch.setattr(registry, "PROJECTS_FILE", archivo)
    monkeypatch.setattr(registry, "REPOSITORY_ROOT", Path(RAIZ))
    assert registry.list_projects() == []


def test_make_id_evita_duplicados():
    assert registry._make_id(Path("Foo Bar"), {"foo-bar"}) == "foo-bar-2"
    assert registry._make_id(Path("Foo Bar"), {"foo-bar", "foo-bar-2"}) == "foo-bar-3"


def test_slugify_conserva_el_id_historico_de_carpetas_con_url_encoding():
    """Documenta el id real de projects.json para la carpeta con %20/%28."""
    assert registry._slugify("DbReports%20%28ReadOnly%29") == "dbreports-20-28readonly-29"


def test_discover_funciona_con_rutas_reales(tmp_path):
    (tmp_path / "api" / ".git").mkdir(parents=True)
    (tmp_path / "api" / "src").mkdir()
    (tmp_path / "api" / "src" / "package.json").write_text("{}")   # subproyecto: no se registra
    (tmp_path / "web").mkdir()
    (tmp_path / "web" / "package.json").write_text("{}")
    (tmp_path / "grupo" / "app").mkdir(parents=True)
    (tmp_path / "grupo" / "app" / "Api.csproj").write_text("")
    (tmp_path / ".oculta" / "x").mkdir(parents=True)
    (tmp_path / ".oculta" / "x" / "package.json").write_text("{}")
    (tmp_path / "node_modules" / "y").mkdir(parents=True)
    (tmp_path / "node_modules" / "y" / "package.json").write_text("{}")

    found = {p["id"]: p for p in registry.discover(tmp_path)}

    assert set(found) == {"api", "web", "app"}
    assert (found["api"]["tech"], found["web"]["tech"], found["app"]["tech"]) == ("git", "node", "dotnet")
    assert found["api"]["git"] is True and found["app"]["projects"] == ["Api.csproj"]
