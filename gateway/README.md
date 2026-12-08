# gateway

Responsable: @samcastroca. Servicio FastAPI sin estado, compatible con la API de OpenAI.
Contrato en [`docs/contrato-api.md`](../docs/contrato-api.md).

## Estructura

| Archivo | Qué hace |
|---|---|
| `app/config.py` | `Settings`: configuración desde variables de entorno (`.env.example`) |
| `app/db.py` | pool asíncrono de psycopg y `database_ok()` (`SELECT 1` con tiempo máximo) |
| `app/main.py` | aplicación FastAPI: lifespan que abre y cierra el pool, `GET /health` |
| `tests/` | pytest; no necesitan base de datos (el pool se sustituye por uno falso) |

El pool se abre sin esperar a la base: la instancia arranca aunque la base esté caída, y cada
petición decide. `/health` responde 503 en `DB_CONNECT_TIMEOUT` segundos (2 por defecto) si la base
no contesta, y vuelve a 200 solo cuando la base regresa, sin reiniciar el gateway.

## Desarrollo

Requiere [uv](https://docs.astral.sh/uv/). Desde `gateway/`:

```bash
uv sync                       # crea .venv con las dependencias del lockfile
uv run pytest                 # tests
uv run ruff check . && uv run ruff format --check .
uv add <paquete>              # nueva dependencia (actualiza pyproject.toml y uv.lock)
```

El CI (`.github/workflows/ci.yml`) corre lo mismo en cada PR.

## Levantarlo con la base de desarrollo

Con `DB_HOST=yb-dev` en el `.env` de la raíz (o en la variable de entorno), desde la raíz:

```bash
docker compose --profile dev up -d --build --wait yb-dev gateway
curl localhost:8080/health    # {"status":"ok","instance":"gateway-1","database":"ok"}
```

Nombrar los servicios levanta solo esos dos, no el clúster de 3 nodos. En el sistema completo
`DB_HOST=haproxy`; hasta que exista HAProxy (#4), ahí `/health` responde 503, que es lo correcto.

**Windows:** el gateway se ejecuta en Docker. psycopg asíncrono no funciona con el event loop por
defecto de Windows (Proactor), así que `uvicorn` directo en Windows no puede conectarse a la base;
los tests no se ven afectados porque no abren conexiones reales.

## Dependencias

`fastapi`, `uvicorn`, `pydantic-settings`, `psycopg[binary,pool]` y `httpx2`. `httpx2` es el
sucesor de `httpx` con la misma API: lo usa el `TestClient` de Starlette y lo usarán los
proveedores (#6, #16).
