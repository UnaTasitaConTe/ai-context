# Fase 0: línea base de IA Context

Fecha: 2026-11-19. Todo lo registrado aquí se midió antes de cualquier cambio de
arquitectura. Sirve como referencia para validar las fases siguientes.

## Versiones

| Componente                | Versión                                                                           |
| ------------------------- | --------------------------------------------------------------------------------- |
| Kiro CLI                  | 3.5.0 (motor v3)                                                                  |
| Valkey                    | 9.1.3 (imagen `valkey/valkey-bundle:latest`; módulos bf, json, ldap, search, lua) |
| Python en la imagen `mcp` | 3.12.16                                                                           |
| SQLite en la imagen `mcp` | 3.46.1 (FTS5, WAL, `THREADSAFE=1`)                                                |
| SDK `mcp`                 | 1.30.0                                                                            |
| uv                        | 0.11.0                                                                            |
| git                       | 2.52.0.windows.1                                                                  |
| `INDEX_SCHEMA`            | 5                                                                                 |

## Estado de producción

- Contenedores: `repo-context-valkey`, `repo-context-mcp` y `pg-cache-mcp`, todos _healthy_.
- Proyecto Compose: `fvp-context`. Volumen Valkey: `fvp-context_fvp_valkey_data`. Red: `fvp-context_default`.
- Persistencia Valkey: AOF `everysec` activo y RDB. `maxmemory=0`, política `noeviction`.
- Proyectos registrados: 19. Namespaces `schema` en Valkey: 21 (2 sin proyecto registrado, pendientes de investigar).

### Claves en Valkey (122.733)

| Prefijo                          | Claves  |
| -------------------------------- | ------- |
| `repoctx:v1:<rid>:chunk`         | 101.163 |
| `repoctx:v1:<rid>:file`          | 21.161  |
| `repoctx:v1:<rid>:schema`        | 21      |
| `repoctx:v1:<rid>:files`         | 20      |
| `repoctx:v1:<rid>:index_version` | 20      |
| `repoctx:v1:<rid>:model`         | 19      |
| `pgmcp:v1:schema`                | 221     |
| `pgmcp:v1:schemadoc`             | 105     |
| `pgmcp:v1:schemameta`            | 1       |
| `pgmcp:v1:stats`                 | 2       |

### Huellas de archivos que no deben cambiar sin autorización (SHA-256, 16 primeros caracteres)

| Archivo                     | Huella           |
| --------------------------- | ---------------- |
| `pyproject.toml`            | 12B1CBD7279856E5 |
| `uv.lock`                   | DCBE5691540C569F |
| `Dockerfile`                | 12363161901A8732 |
| `docker-compose.yml`        | 098F767C0A9259AC |
| `valkey/users.acl`          | 9E2FDA2213BFC887 |
| `.env`                      | AB1D99DA38AF9A8F |
| `pg-mcp.env`                | 022A588A9F9CF6F6 |
| `projects.json`             | EF623AF50B5C1C7E |
| `~/.kiro/settings/mcp.json` | 3C6D9A42D0B62A44 |

## Respaldos

- Copia del proyecto (sin `.venv` ni `.cache`): `C:\Users\TomasMauricioRodrigu\ai-context-backups\fase0-20261119-133100\`
  con `MANIFEST.sha256` (64 archivos) y ACL restringida al usuario. Está fuera de
  `C:\REPOSITORIOS` para que `registry.discover()` no la registre como proyecto.
- RDB: `backups/valkey-20261119-133018/dump.rdb` (117.975.582 bytes).
  SHA-256: `9f5e9ca1c2b26a2bed467a979e8d14508755c41442267b00cab1ccc215eed917`.

### Prueba de restauración

Se restauró una copia del RDB en un contenedor temporal sin puertos publicados, sin
volumen persistente y con `appendonly no`. El contenedor y la copia se eliminaron al
terminar.

| Comprobación                       | Resultado                                         |
| ---------------------------------- | ------------------------------------------------- |
| `valkey-check-rdb`                 | `RDB looks OK`, 122.733 claves, 19 con expiración |
| `DBSIZE` restaurado frente al vivo | 122.733 y 122.733                                 |
| Conteo por prefijo                 | Idéntico al vivo                                  |
| Módulos e índice FT                | Cargados; existe `pgmcp:v1:idx:schema:fvp`        |

## Calidad de recuperación (`eval/baseline-fase0.json`)

Proyecto `makers-module-mffvp-backend`, `index_version` 40, 5.382 archivos indexados.

| Conjunto  | Casos | recall@1 | recall@5 | recall@10 | MRR   |
| --------- | ----- | -------- | -------- | --------- | ----- |
| principal | 25    | 0,56     | 0,72     | 0,80      | 0,628 |
| holdout   | 12    | 0,167    | 0,417    | 0,50      | 0,283 |

La ejecución de `eval` no escribió ningún blob de modelo (19 antes y 19 después).

## Pruebas

`tests/unit`: 86 pruebas, sin Valkey ni red. `tests/conftest.py` fija `VALKEY_URL` a un
puerto inalcanzable antes de importar los módulos, de modo que ninguna prueba puede
tocar el Valkey real. Se ejecutan sin modificar `pyproject.toml` ni `uv.lock`:

```powershell
uv run --frozen --project . --with pytest python -m pytest tests -q -p no:cacheprovider
```

Las pruebas `test_clear_no_alcanza_los_dominios_nuevos` documentan que los prefijos
`repoctx:{ledger,memory,graph,invalidation}:v1:*` no pueden casar con el patrón de `clear()`.

## Observaciones registradas (sin corregir en esta fase)

- `registry.normalize` no resuelve `..` en rutas de Windows: `C:\REPOSITORIOS\..\Windows`
  pasa `is_within_root`. No es explotable hoy porque las herramientas usan siempre
  `project["root"]` del registro, pero conviene endurecerlo.
- `docs/rules.md` (antes `.kiro/settering/rules.md`) es el PBI de arquitectura de referencia.
- El README documenta el hook `repo-context-reindex-stop.json`, que no está instalado.
- `scripts/pg-mcp-service.ps1` describe `pg-mcp` en el host, pero hoy corre en Docker en el mismo puerto.
- `.dockerignore` no existía: cada build enviaba unos 608 MB de contexto, incluidos `.env` y backups.
