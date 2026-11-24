"""Descarga del modelo de embeddings por inactividad (Fase 10), sin cargar fastembed."""
from pg_cache_mcp import semantic


def test_modelo_ocioso_se_descarga(monkeypatch):
    monkeypatch.setattr(semantic, "_model", object())
    monkeypatch.setattr(semantic, "_model_used", 1000.0)
    assert semantic.unload_idle(1800, now=2000.0) is False  # usado hace menos de 30 min
    assert semantic._model is not None
    assert semantic.unload_idle(1800, now=3000.0) is True
    assert semantic._model is None
    assert semantic.unload_idle(1800, now=9000.0) is False  # ya descargado
