# LLM Gateway distribuido

Proyecto final de Bases de Datos Distribuidas. Un gateway compatible con la API de OpenAI por el
que pasan todas las peticiones a LLMs de una organización: autentica a cada equipo, hace cumplir
su presupuesto, enruta al proveedor (Ollama, Gemini, mock) con conmutación ante fallos y registra
cada petición. Su estado vive en un clúster YugabyteDB de 3 nodos (RF3) en Docker Compose, y el
sistema debe seguir operando con un nodo caído **sin sobregasto y sin perder registros**.

La especificación es [el informe](docs/informe/Informe_LLM_Gateway_Distribuido.pdf). Ante una duda
de alcance, manda el informe; si el equipo se aparta de él, queda un ADR en [`docs/adr/`](docs/adr/).

## Mapa del repositorio

| Ruta | Qué va | Responsable |
|---|---|---|
| `infra/yugabyte`, `infra/haproxy`, `db/`, `scripts/` | clúster, balanceo de la base, esquema, consultas, pruebas de fallos e integridad | @LuisCastillo04 (datos e infra) |
| `gateway/`, `dashboard/`, `loadtest/`, `infra/nginx` | FastAPI, proveedores, Streamlit, Locust, balanceo del gateway | @samcastroca (aplicación e IA) |
| `docs/` | contratos, arquitectura, ADRs, pruebas, sustentación | ambos |
| `docker-compose.yml` | único archivo de Compose de todo el sistema | ambos (cada uno su servicio) |

Los contratos entre frentes son [`docs/modelo-datos.md`](docs/modelo-datos.md) (tablas y SQL) y
[`docs/contrato-api.md`](docs/contrato-api.md) (endpoints y errores). Código que los contradiga se
corrige, o se cambia el contrato primero en un PR que apruebe el otro integrante.

## Invariantes

Son la respuesta a la pregunta problema y lo que se defiende en la sustentación:

- **Reserva atómica**: el saldo se verifica y descuenta en una sola sentencia condicional
  (`UPDATE ... WHERE spent + :costo <= budget`) que en la misma sentencia deja el log en
  `reserved` (ADR 0004). Cero filas → 429.
- **Estimación como cota superior**: la reserva cuenta la entrada en bytes UTF-8 con el precio
  máximo de la cadena del alias, y el gateway siempre reenvía el límite de salida al proveedor; así
  el costo real nunca supera lo reservado. Regla exacta en `docs/contrato-api.md`.
- **Cierre en una transacción**: log `reserved` → `success` + ajuste de la reserva +
  `request_payloads` juntos. Si todos los proveedores fallan, la reserva se libera y el log queda
  `provider_error`. Reintentar cualquier paso es seguro (idempotencia por `request_id`).
- **Dinero exacto**: `NUMERIC(20,12)` en USD y precios por millón de tokens; nunca `float`.
- **Gateway sin estado**: presupuestos, consumo y claves viven solo en la base.
- **Fail closed**: sin quórum o sin poder registrar el gasto, el gateway responde 503.
- **API keys**: se guarda solo su hash SHA-256.
- **Sharding**: `request_logs` y `request_payloads` llevan PK hash por `request_id`; el equipo va
  en una columna aparte, para repartir la carga de un equipo con mucho tráfico.
- Respuestas completas, sin streaming (`stream=true` → 400).

## Comandos

Se agregan aquí cuando el issue que los crea se fusiona.

- Python: `uv` con un `pyproject.toml` por servicio; dentro del servicio, `uv run pytest` y
  `uv run ruff check . && uv run ruff format --check .`.
- En Windows: `PYTHONUTF8=1 python ...` (con `python`, no `python3`).
- Sistema completo: `docker compose up -d --build --wait` (3 nodos, HAProxy, dos gateways, Nginx y
  dashboard en <http://localhost:8501>);
  `docker compose down -v` borra los datos. Estado: `docker exec yb-node-1 bin/yb-admin -master_addresses
  yb-node-1:7100,yb-node-2:7100,yb-node-3:7100 list_all_tablet_servers`. SQL en un nodo:
  `docker exec -it yb-node-1 bin/ysqlsh -h yb-node-1`. Más en `infra/yugabyte/README.md`.
- Nodo de desarrollo: `docker compose --profile dev up -d --wait yb-dev` (YSQL en
  `localhost:5434`).
- HAProxy: YSQL del clúster en `localhost:15433` (dentro de Compose, `haproxy:5433`);
  estadísticas en <http://localhost:8404>. Tras cambiar `haproxy.cfg`: `docker compose restart haproxy`.
- Esquema (idempotente): `docker exec yb-node-1 bin/ysqlsh -h yb-node-1 -v ON_ERROR_STOP=1 -f
  db/schema.sql` (en desarrollo, `yb-dev` en los dos lugares). `db/` está montada en cada nodo.
- Datos de prueba (idempotente, después del esquema): lo mismo con `-f db/seed.sql`.
- API keys: `uv run --directory scripts generar_api_key.py crear <equipo>` (también `listar` y
  `revocar <prefijo>`); `--port 5434` para `yb-dev`. Tests con la base:
  `YSQL_PRUEBAS_PORT=15433 uv run pytest` dentro de `scripts/`.
- Concurrencia (#11): `uv run --directory scripts prueba_concurrencia.py reservas` (sin
  sobregasto) y `... ciclo --duracion 60 --apagar yb-node-2 --apagar-a 15 --encender-a 40`
  (flujo completo con un nodo caído). Planes: `uv run --directory scripts explicar_sentencias.py
  --nueva` (las series del dashboard, #15: `--dashboard`). Ambos usan bases propias, nunca la
  del sistema.
- Integridad (#19), después de una prueba: `uv run --directory scripts verificar_integridad.py
  [--respuestas <csv de Locust>]`. Sale con 1 y nombra la verificación que falló.
- Fallos de nodos (#18), con el sistema levantado: `uv run --directory scripts prueba_fallos.py`
  (un nodo y dos nodos; apaga contenedores y los deja sanos al terminar, ~3 min).
- Gateway en desarrollo: con `DB_HOST=yb-dev` en `.env`,
  `docker compose --profile dev up -d --build --wait yb-dev nginx` (levanta también `gateway-1` y
  `gateway-2`) y `curl localhost:8080/health`.
  Se ejecuta en Docker, no con `uvicorn` en Windows (psycopg asíncrono no soporta su event loop).
  Detalle en `gateway/README.md`. Tests de integración del gateway contra `yb-dev`:
  `GATEWAY_TEST_DB_PORT=5434 uv run pytest` dentro de `gateway/`.
- Gateway: API compatible con OpenAI en `http://localhost:8080/v1` vía Nginx. Alias `chat-default`
  (Gemini → Ollama → mock), `gemini`, `ollama` y `mock`; ejemplo con el SDK `openai` en `README.md`.
  Ollama corre en el host: `ollama serve` y `ollama pull llama3.2:1b`. Gemini: `GEMINI_API_KEY` en `.env`.
- Carga (#20), con el sistema levantado: `uv run escenario.py` dentro de `loadtest/` (Locust por Nginx,
  `yb-node-2` apagado de t=40 a t=80, integridad al final; `--sin-fallo`, `--equipo`). Resultados en
  `loadtest/results/<fecha>/resumen.md`.
- Demo (#22): guion paso a paso y plan B en `docs/sustentacion.md`; video de respaldo en el release
  `demo-2026-12-08`. Antes de la demo, `docker compose down -v` y desde cero (la demo gasta el US$1).
- Prueba a mano con LangChain (#64): `uv run ejemplos/prueba_langchain.py` con `API_KEY` exportada
  (presupuesto en vivo; `--agente` para herramientas). Cómo apagar nodos mientras corre: `ejemplos/README.md`.
- Caché de respuestas (#24, opcional): `CACHE_TTL_S=300` en `.env` (0 = apagada, por defecto) y
  recrear los gateways; la respuesta trae `X-Gateway-Cache: hit|miss`. ADR 0005.
- API keys desde el dashboard (#58): página «API keys», activa solo con `DASHBOARD_ADMIN_PASSWORD`
  en `.env` (y `docker compose up -d --wait dashboard`). Sentencias en `db/queries/claves/`.
- Dashboard (#17): `uv run pytest` en `dashboard/`; `DASHBOARD_TEST_DB_PORT=15433 uv run pytest` también
  contra el clúster. Usa `db/queries/dashboard/` y `db/queries/claves/` tal cual (sin SQL propio). Detalle en `dashboard/README.md`.

## Cómo se trabaja

El detalle está en [`CONTRIBUTING.md`](CONTRIBUTING.md); lo esencial:

- Cada cambio nace de un issue. Rama `tipo/<n-issue>-slug` (`feat/12-reserva-gateway`),
  Conventional Commits en español, sin `Co-Authored-By`.
- PR a `main` con `Closes #n` y la evidencia de cada criterio de aceptación (salida de comandos).
  `main` solo acepta PRs; la aprobación no es obligatoria para fusionar, pero se pide revisión al
  otro integrante y, si se fusionó sin ella, la hace después en el mismo PR.
- Al revisar, el revisor debe poder explicar el cambio: la sustentación vale el 50 % y cada
  integrante defiende también el frente que no escribió.

## Documentación viva

La documentación se actualiza en el **mismo PR** que cambia el comportamiento:

- Cambia un comando, variable de entorno, puerto o servicio → `README.md`, `.env.example` y la
  sección Comandos de este archivo.
- Cambia una tabla, columna o sentencia → `docs/modelo-datos.md`.
- Cambia un endpoint, campo o código de error → `docs/contrato-api.md`.
- Una decisión de diseño nueva o un desvío del informe → un ADR nuevo en `docs/adr/`.
- Al cerrar cada etapa: correr la skill `update-docs` y marcar la etapa en la tabla de estado del
  `README.md`.
