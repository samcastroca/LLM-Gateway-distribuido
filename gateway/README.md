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
| `app/sql.py` | carga `db/queries/*.sql`, la única fuente del SQL (en la imagen se copia junto a `gateway/`) |
| `app/billing.py` | regla de costo del contrato con `Decimal`: estimación (cota superior) y costo real |
| `app/ledger.py` | reserva, cierre y liberación contra la base; un error de base → 503 |
| `tests/` | pytest; los unitarios usan un pool y un ledger falsos; `test_flujo_db.py` usa YugabyteDB real |

El pool se abre sin esperar a la base: la instancia arranca aunque la base esté caída, y cada
petición decide. `/health` responde 503 en `DB_CONNECT_TIMEOUT` segundos (2 por defecto) si la base
no contesta, y vuelve a 200 solo cuando la base regresa, sin reiniciar el gateway.

## Desarrollo

Requiere [uv](https://docs.astral.sh/uv/). Desde `gateway/`:

```bash
uv sync                       # crea .venv con las dependencias del lockfile
uv run pytest                 # tests unitarios (los de integración se omiten)
GATEWAY_TEST_DB_PORT=5434 uv run pytest   # también los de integración, con yb-dev levantado
uv run ruff check . && uv run ruff format --check .
uv add <paquete>              # nueva dependencia (actualiza pyproject.toml y uv.lock)
```

El CI (`.github/workflows/ci.yml`) corre lo mismo en cada PR (sin base: omite los de integración).
Los de integración crean una base propia por test, con `db/schema.sql` y `db/seed.sql`, y la
borran al terminar; nunca tocan la del sistema.

## Levantarlo con la base de desarrollo

Con `DB_HOST=yb-dev` en el `.env` de la raíz (o en la variable de entorno), desde la raíz:

```bash
docker compose --profile dev up -d --build --wait yb-dev nginx
curl localhost:8080/health    # {"status":"ok","instance":"gateway-1","database":"ok"}
```

Nombrar los servicios levanta solo `yb-dev`, Nginx y sus dependencias (las dos instancias), no el
clúster de 3 nodos. En el sistema completo (`docker compose up -d --wait`, `DB_HOST=haproxy`) las
instancias entran al clúster por HAProxy. Se llega a ellas solo por Nginx
([`infra/nginx/README.md`](../infra/nginx/README.md)); `X-Gateway-Instance` dice cuál respondió.

**Windows:** el gateway se ejecuta en Docker. psycopg asíncrono no funciona con el event loop por
defecto de Windows (Proactor), así que `uvicorn` directo en Windows no puede conectarse a la base;
los tests no se ven afectados porque no abren conexiones reales.

## Endpoints `/v1`

Siguen [`docs/contrato-api.md`](../docs/contrato-api.md). Orden de validación de
`/v1/chat/completions`: autenticación (401) → esquema del cuerpo (400 `invalid_request`, nunca el 422
de FastAPI) → `stream`, `n` y `functions` (400) → límite de salida (400 `max_tokens_too_large`) → alias
(404). El límite efectivo (`max_completion_tokens` → `max_tokens` → `DEFAULT_MAX_TOKENS`) se envía
siempre al proveedor.

`response_format` (`json_object` o `json_schema`, #60) se valida en el esquema y se reenvía a Ollama y
Gemini. El mock responde un JSON mínimo que cumple el esquema (`app/providers/json_ejemplo.py`), así
las pruebas y la demo cubren la salida estructurada sin un modelo real.

Herramientas (#62): `tools`, `tool_choice` y `parallel_tool_calls` se reenvían a Ollama y Gemini, con
los mensajes `assistant` con `tool_calls` y los `tool` con su resultado. La estimación suma los bytes
de las herramientas y `TOOLS_OVERHEAD_TOKENS`. A Gemini se le completa la firma de las llamadas que
el cliente no devolvió (`extra_content`). El mock pide la primera herramienta (o la de `tool_choice`)
con argumentos de ejemplo y, al recibir el resultado, responde texto. Las peticiones con herramientas
no se cachean.

## Presupuesto y registro

Pasos 2–4 del flujo (`docs/modelo-datos.md`), con las sentencias de `db/queries/` tal cual:

1. Precio del modelo real (`model_price.sql`), **una vez**: sirve para estimar y para cobrar, así un
   cambio de precio en medio de la petición no rompe la cota superior.
2. Estimación (`billing.estimate_cost`) y reserva atómica (`reserve.sql`). Sin fila: se abre el mes
   (`open_period.sql`) y se reintenta una vez; si sigue sin fila, `reject.sql` → 429 `budget_exceeded`.
3. Proveedor. Si falla → `release.sql` (devuelve la reserva, log `provider_error`) → 502.
4. Cierre en **una transacción** (`settle.sql` + `settle_payload.sql`): log `success`, `spent` ajustado
   al costo real y los textos en `request_payloads` → 200.

El pool trabaja en `autocommit`: la reserva queda confirmada antes de llamar al proveedor. Si la base
sigue fallando después de los reintentos → 503 (fail closed); si ocurre en el cierre, la reserva
queda retenida en `reserved`.

## Reintentos

`app/retry.py` porta la referencia de `scripts/flujo.py` y la tabla del contrato
(`docs/modelo-datos.md`, «Errores que el gateway reintenta»):

| Clase | Errores | Qué se hace |
|---|---|---|
| transitorio | `40001`, `40P01`, `57014` | repetir: la sentencia no se aplicó |
| ambiguo | `XX000`, clase `08`, `57P01`–`57P03`, conexión cerrada sin SQLSTATE | repetir con la regla del error ambiguo |
| conexión | sin conexión libre o no se pudo conectar | repetir con otra conexión |
| otro | `22xxx`, `23xxx`, `42xxx`… | no se reintenta: error de programación (500) |

Cada paso (autenticación, precio, reserva, cierre, liberación) se reintenta como **unidad
completa** con una conexión nueva, esperando de 50 ms a 1 s con jitter, hasta `DB_RETRY_DEADLINE`
segundos (60, elegido con la medición de #49 en `docs/pruebas.md`). Agotado el plazo: 503 `database_unavailable` con `Retry-After: 2`. Cada sentencia
tiene un máximo de `DB_STATEMENT_TIMEOUT_MS` (10 s), que también se reintenta.

Reintentar nunca cobra dos veces (ADR 0004): tras un error ambiguo, la reserva consulta la petición
(`find_request.sql`) antes de repetirse y un `23505` significa que ya se había confirmado; un cierre
o una liberación repetidos encuentran el log fuera de `reserved` y no tocan nada.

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

`OpenAICompatibleProvider` (`app/providers/openai_compat.py`) cubre **Ollama** y **Gemini**: los dos
hablan el protocolo de OpenAI, así que solo cambian la URL, la clave y el tiempo máximo. Comparten
un `httpx2.AsyncClient` que abre y cierra el lifespan. Envía siempre `max_tokens`; un error de red,
timeout, HTTP distinto de 200 o una respuesta sin texto → `ProviderError` con un resumen corto (el
código HTTP y el código de error del proveedor), nunca la clave ni el cuerpo completo. Gemini sin
clave falla sin llamar a la red.

**Cadena de conmutación** (`app/aliases.py`, `app/v1.py`): el endpoint lee el precio de cada
eslabón, reserva con el máximo, prueba los eslabones en orden y cierra con el precio de quien
respondió (`attempts` = eslabones probados). Si todos fallan, libera la reserva con el resumen de
cada fallo y responde 502. Los alias y sus cadenas están en `docs/contrato-api.md`.

## Dependencias

`fastapi`, `uvicorn`, `pydantic-settings`, `psycopg[binary,pool]` y `httpx2`. `httpx2` es el
sucesor de `httpx` con la misma API: lo usa el `TestClient` de Starlette y lo usarán los
proveedores (#6, #16).
