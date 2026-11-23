"""Configuración de la persistencia SQLite (Fase 2).

Solo variables de entorno, sin cargar `.env`: en el host no se define
REPO_CONTEXT_DB_PATH, de modo que el shim y el CLI nunca abren la base. La
define únicamente el servicio `context-mcp` en `compose.yml`.
"""
from __future__ import annotations

import os
from pathlib import Path

# Ruta de la base. None: la persistencia está desactivada en este proceso.
DB_PATH = os.getenv("REPO_CONTEXT_DB_PATH") or None

# Espera máxima ante un bloqueo de otro escritor antes de fallar.
DB_BUSY_TIMEOUT_MS = int(os.getenv("REPO_CONTEXT_DB_BUSY_TIMEOUT_MS", "5000"))

# Carpeta de migraciones (`NNNN_<nombre>.sql`), junto a los paquetes del stack.
MIGRATIONS_DIR = Path(
    os.getenv("REPO_CONTEXT_MIGRATIONS_DIR")
    or Path(__file__).resolve().parents[1] / "migrations"
)
