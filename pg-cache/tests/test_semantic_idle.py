"""Descarga del modelo de embeddings por inactividad (Fase 10), sin cargar fastembed."""
from pg_cache_mcp import embeddings


def test_modelo_ocioso_se_descarga(monkeypatch):
    monkeypatch.setattr(embeddings, "_model", object())
    monkeypatch.setattr(embeddings, "_model_used", 1000.0)
    assert embeddings.unload_idle(1800, now=2000.0) is False  # usado hace menos de 30 min
    assert embeddings._model is not None
    assert embeddings.unload_idle(1800, now=3000.0) is True
    assert embeddings._model is None
    assert embeddings.unload_idle(1800, now=9000.0) is False  # ya descargado
