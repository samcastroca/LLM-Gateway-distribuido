# gateway

Responsable: @samcastroca. Servicio FastAPI sin estado, compatible con la API de OpenAI.
Contrato en [`docs/contrato-api.md`](../docs/contrato-api.md).

## Estructura

| Archivo | Qué hace |
|---|---|
| `app/config.py` | `Settings`: configuración desde variables de entorno (`.env.example`) |
| `app/db.py` | pool asíncrono de psycopg, dependencia `get_pool` y `database_ok()` (`SELECT 1` con tiempo máximo) |
| `app/errors.py` | `APIError` con el formato de error de OpenAI, `X-Request-Id` / `X-Gateway-Instance` en toda respuesta |
| `app/auth.py` | dependencia `require_team`: `Authorization: Bearer` → SHA-256 → `api_keys` → `team_id` |
| `app/main.py` | aplicación FastAPI: lifespan que abre el pool y crea los proveedores, `GET /health` |
| `app/v1.py` | `POST /v1/chat/completions` y `GET /v1/models` (validación del contrato, límite de salida) |
| `app/schemas.py` | cuerpo aceptado de `/v1/chat/completions` (campos desconocidos se ignoran) |
| `app/aliases.py` | alias lógicos → (proveedor, modelo real); por ahora solo `mock` → `mock-1` |
| `app/providers/` | interfaz `Provider` y proveedores (por ahora, `MockProvider`) |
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
(`docker compose up -d --wait`, `DB_HOST=haproxy`) el gateway entra al clúster por HAProxy.

**Windows:** el gateway se ejecuta en Docker. psycopg asíncrono no funciona con el event loop por
defecto de Windows (Proactor), así que `uvicorn` directo en Windows no puede conectarse a la base;
los tests no se ven afectados porque no abren conexiones reales.

## Endpoints `/v1`

Siguen [`docs/contrato-api.md`](../docs/contrato-api.md). Orden de validación de
`/v1/chat/completions`: autenticación (401) → esquema del cuerpo (400 `invalid_request`, nunca el 422
de FastAPI) → `stream`, `n` y `tools` (400) → límite de salida (400 `max_tokens_too_large`) → alias
(404). El límite efectivo (`max_completion_tokens` → `max_tokens` → `DEFAULT_MAX_TOKENS`) se envía
siempre al proveedor. Si el proveedor falla → 502 `all_providers_failed`. La reserva de presupuesto y
el registro llegan en #12.

`tests/test_v1.py` incluye una prueba con el **SDK real de OpenAI** sobre el `TestClient` (ambos usan
`httpx2`), así la compatibilidad se comprueba en cada PR sin red.

## Autenticación

Las rutas protegidas declaran `team_id: Annotated[UUID, Depends(require_team)]`. La clave se
convierte en su SHA-256 y se busca con la consulta del contrato (`docs/modelo-datos.md`): una
lectura puntual por PK en cada petición, sin caché (gateway sin estado). Falta, no existe o está
revocada → 401 `invalid_api_key`, mismo mensaje en los tres casos. Base caída → 503
`database_unavailable` en `DB_CONNECT_TIMEOUT` segundos, que también es la espera máxima del pool
por una conexión. La clave nunca se registra ni aparece en una respuesta.

## Proveedores

Todo proveedor implementa `Provider` (`app/providers/base.py`): un atributo `name` y
`async complete(ChatRequest) -> ChatResult`. `ChatRequest` lleva el modelo **real** del proveedor
y el límite de salida efectivo, que siempre se envía (regla de costo del contrato). Un fallo se
señala con `ProviderError`, que la cadena de conmutación (#16) captura para pasar al siguiente.

`MockProvider` (pruebas de carga, sin costo):

- Espera `MOCK_LATENCY_MS` y falla con probabilidad `MOCK_ERROR_RATE` (0 nunca, 1 siempre).
- Tokens deterministas: entrada = ⌈bytes UTF-8 / 4⌉ + 4 por mensaje (siempre por debajo de la
  estimación del contrato); salida = 50 tokens o el límite si es menor (`finish_reason=length`).
  La misma petición cuesta siempre lo mismo, así #19 puede cuadrar costos exactos.

## Dependencias

`fastapi`, `uvicorn`, `pydantic-settings`, `psycopg[binary,pool]` y `httpx2`. `httpx2` es el
sucesor de `httpx` con la misma API: lo usa el `TestClient` de Starlette y lo usarán los
proveedores (#6, #16).
