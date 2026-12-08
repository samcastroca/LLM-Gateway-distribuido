# scripts

Responsable: @LuisCastillo04. Generador de API keys (#8), pruebas de fallos de nodos (#18) y
verificación de integridad (#19).

Proyecto `uv` propio ([`pyproject.toml`](pyproject.toml)). Los scripts corren en el host y entran a
la base por HAProxy (`127.0.0.1:15433`). No hace falta instalar nada a mano: `uv run` crea el
entorno la primera vez.

## API keys: `generar_api_key.py`

Requiere el clúster levantado, el esquema y el seed aplicados ([`db/README.md`](../db/README.md)).
Desde la raíz del repo:

```bash
uv run --directory scripts generar_api_key.py crear soporte
```

```
sk-gw-ahNbwbeE...
Clave del equipo soporte (prefijo sk-gw-ahNbwbeE). Se muestra solo esta vez: guárdala ahora. En la base queda únicamente su hash.
```

La clave se imprime **una sola vez** y solo después de quedar guardada. En `api_keys` quedan su
SHA-256 y el prefijo (`sk-gw-` y 8 caracteres), nunca la clave. Va sola en stdout y el aviso va
en stderr, así se puede capturar:

```bash
API_KEY=$(uv run --directory scripts generar_api_key.py crear herramientas-internas)
```

```powershell
$env:API_KEY = uv run --directory scripts generar_api_key.py crear herramientas-internas
```

Listar las claves (prefijo y estado) y revocar una por su prefijo o con la clave completa:

```bash
uv run --directory scripts generar_api_key.py listar [equipo]
uv run --directory scripts generar_api_key.py revocar sk-gw-ahNbwbeE
```

```
equipo                 prefijo         estado   creada (UTC)      revocada (UTC)
soporte                sk-gw-ahNbwbeE  revoked  2026-12-08 02:51  2026-12-08 02:51
```

Una clave revocada deja de autenticar en la petición siguiente, porque el gateway no tiene estado
y consulta `api_keys` en cada petición. Revocar dos veces no cambia nada.

| Opción o variable | Por defecto | Uso |
|---|---|---|
| `--host` | `127.0.0.1` | host de YSQL |
| `--port` | `HAPROXY_YSQL_PORT` o `15433` | `5434` para el nodo de desarrollo `yb-dev` |
| `DB_NAME`, `DB_USER`, `DB_PASSWORD` | `yugabyte` | credenciales, como en `.env.example` |

Salida: `0` si todo salió bien, `1` si el equipo o la clave no existen y `2` si no hay conexión.

## Tests

```bash
cd scripts
uv run pytest                           # unitarios: formato de la clave, hash y prefijo
YSQL_PRUEBAS_PORT=15433 uv run pytest   # además, de punta a punta contra el clúster
uv run ruff check . && uv run ruff format --check .
```

Los de punta a punta crean la base `prueba_api_keys` con el esquema y el seed, corren el script
y la borran al terminar. En el CI corren solo los unitarios, porque allí no hay clúster.
