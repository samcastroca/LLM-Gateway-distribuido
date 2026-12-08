# LLM Gateway distribuido

Plataforma central y tolerante a fallos para el consumo de modelos de lenguaje en una
organización, construida sobre un clúster multinodo de YugabyteDB en Docker.

Las aplicaciones de cada equipo apuntan al gateway en lugar de al proveedor, cambiando solo la
`base_url` de su cliente de OpenAI. El gateway autentica al equipo, reserva el costo contra su
presupuesto, envía la petición al proveedor (con conmutación si falla) y registra el uso. Todo el
estado vive en un clúster YugabyteDB de 3 nodos con factor de replicación 3, de modo que el
sistema sigue funcionando con un nodo apagado sin exceder presupuestos ni perder registros.

> **Pregunta problema.** ¿Cómo diseñar un gateway centralizado para el consumo de LLMs cuya capa
> de datos permanezca disponible ante la caída de un servidor, garantizando al mismo tiempo que
> ningún equipo exceda su presupuesto y que no se pierda ningún registro de uso?

## Arquitectura

```mermaid
flowchart TD
    C[Aplicaciones cliente<br/>API key por equipo] --> N[Nginx]
    N --> G1[Gateway 1<br/>FastAPI]
    N --> G2[Gateway 2<br/>FastAPI]
    G1 --> H[HAProxy]
    G2 --> H
    G1 --> P[Proveedores<br/>Ollama · Gemini · Mock]
    G2 --> P
    H --> Y1[(yb-node-1)]
    H --> Y2[(yb-node-2)]
    H --> Y3[(yb-node-3)]
    D[Dashboard<br/>Streamlit] --> H
```

Detalle en [`docs/arquitectura.md`](docs/arquitectura.md):
- [flujo de una petición](docs/arquitectura.md#flujo-de-una-petición), con el SQL de cada paso;
- [qué pasa ante cada falla](docs/arquitectura.md#comportamiento-ante-fallos);
- [cómo se distribuyen los datos](docs/arquitectura.md#distribución-de-los-datos): fragmentación
  horizontal, replicación y fragmentación vertical, con evidencia del clúster;
- [latencia antes, durante y después de apagar un nodo](docs/arquitectura.md#latencia-antes-durante-y-después-de-la-falla).

El modelo de datos está en [`docs/modelo-datos.md`](docs/modelo-datos.md) y la API, en
[`docs/contrato-api.md`](docs/contrato-api.md).

## Video de la demostración

[**demo-llm-gateway.mp4**](https://github.com/samcastroca/congenial-octo-guacamole/releases/download/demo-2026-12-08/demo-llm-gateway.mp4)
(2 min 40 s, sin audio; [release](https://github.com/samcastroca/congenial-octo-guacamole/releases/tag/demo-2026-12-08)):
el dashboard durante el escenario del informe §9. Carga con Locust contra el equipo de US$1,
`docker stop yb-node-2` a mitad, el tráfico que sigue con un nodo caído, el presupuesto que frena con
429 y una petición real con Ollama. 0 fallos e integridad TODO OK. El guion de la demo en vivo está en
[`docs/sustentacion.md`](docs/sustentacion.md#guion-de-la-demo-en-vivo).

## Cómo levantarlo desde cero

Requisitos: Docker con Compose (unos 6 GB de memoria para los contenedores; con menos funciona,
pero más lento), [uv](https://docs.astral.sh/uv/) y, para los modelos reales, Ollama y una clave de
Gemini (opcionales). Desde la raíz del repo:

```bash
cp .env.example .env                       # 1. configuración (GEMINI_API_KEY opcional)
docker compose up -d --build --wait        # 2. 3 nodos de YugabyteDB, HAProxy, dos gateways, Nginx y dashboard
docker exec yb-node-1 bin/ysqlsh -h yb-node-1 -v ON_ERROR_STOP=1 -f db/schema.sql   # 3. tablas
docker exec yb-node-1 bin/ysqlsh -h yb-node-1 -v ON_ERROR_STOP=1 -f db/seed.sql     # 4. equipos y precios
uv run --directory scripts generar_api_key.py crear soporte                          # 5. una API key
curl localhost:8080/health                 # {"status":"ok","instance":"gateway-1","database":"ok"}
```

Con volúmenes nuevos, el paso 2 tarda unos 2 minutos: YugabyteDB inicializa el clúster. Luego, abrir el
dashboard en <http://localhost:8501> y hacer la primera petición (abajo). Para empezar otra vez desde
cero: `docker compose down -v` (borra todos los datos) y repetir desde el paso 2.

Para desarrollar el gateway sin el clúster: `DB_HOST=yb-dev` en `.env` y
`docker compose --profile dev up -d --build --wait yb-dev nginx`
(detalle en [`gateway/README.md`](gateway/README.md)).

| En el host | Qué es |
|---|---|
| `localhost:15433` | YSQL del clúster a través de HAProxy (usuario y base `yugabyte`) |
| <http://localhost:8404> | estadísticas de HAProxy: estado UP/DOWN de cada nodo |
| <http://localhost:7000> (`:7001`, `:7002`) | UI del master de YugabyteDB en `yb-node-1` (`-2`, `-3`) |
| `localhost:5434` | YSQL del nodo de desarrollo `yb-dev` (solo con `--profile dev`) |
| <http://localhost:8080/v1> | Nginx (`GATEWAY_PORT`): API compatible con OpenAI, repartida entre `gateway-1` y `gateway-2`; `/health` sin autenticación |
| <http://localhost:8501> | dashboard (`DASHBOARD_PORT`): estado de los nodos, tráfico, latencia y gasto por equipo ([detalle](dashboard/README.md)) |

Detalle del clúster, comandos de estado y tiempos medidos en
[`infra/yugabyte/README.md`](infra/yugabyte/README.md); el balanceo de la base, en
[`infra/haproxy/README.md`](infra/haproxy/README.md).

### Obtener una API key

Cada equipo usa su propia clave. Se crea con el script de [`scripts/`](scripts/README.md), que la
imprime **una sola vez**; la base guarda solo su hash:

```bash
uv run --directory scripts generar_api_key.py crear soporte          # imprime sk-gw-...
uv run --directory scripts generar_api_key.py listar                 # prefijos y estado
uv run --directory scripts generar_api_key.py revocar sk-gw-AbCdEfGh # por su prefijo
```

También desde el dashboard, en la página **«API keys»**: con `DASHBOARD_ADMIN_PASSWORD` en `.env`
(y `docker compose up -d --wait dashboard`) se crean, listan y revocan con una contraseña de
administración. Sin la variable, la página queda desactivada ([detalle](dashboard/README.md#api-keys-58)).

Equipos del seed: `soporte` (US$50), `marketing` (US$20) y `herramientas-internas` (US$1, el de
la demo). Modelos y precios en [`db/README.md`](db/README.md#cargar-los-datos-de-prueba).

### Usarlo desde una aplicación

Cualquier cliente de OpenAI funciona cambiando solo `base_url` y `api_key`:

```python
from openai import OpenAI

client = OpenAI(base_url="http://localhost:8080/v1", api_key="sk-gw-...")  # clave del equipo
respuesta = client.chat.completions.create(
    model="mock",  # alias del gateway; GET /v1/models los lista
    messages=[{"role": "user", "content": "¿Qué es Raft?"}],
    max_completion_tokens=200,
)
print(respuesta.choices[0].message.content, respuesta.usage)
```

Para probarlo sin instalar nada: `uv run --no-project --with openai python ejemplo.py`. Endpoints,
errores y reglas de costo en [`docs/contrato-api.md`](docs/contrato-api.md).

Con **LangChain** es lo mismo: `ChatOpenAI(model="chat-default", base_url="http://127.0.0.1:8080/v1",
api_key="sk-gw-...")`. Funcionan `invoke`, `batch`, las cadenas con prompts, la salida estructurada
(`with_structured_output(Modelo)`) y las herramientas (`bind_tools` y agentes) con Gemini,
`chat-default` y el mock. `llama3.2:1b` es demasiado pequeño para llamar herramientas bien: devuelve
argumentos mal formados, también sin el gateway. `stream()` no funciona: el gateway responde 400.

Para probarlo a mano, [`ejemplos/`](ejemplos/README.md) tiene un script con LangChain que muestra en
vivo cómo frena el presupuesto (429) y qué pasa al apagar nodos: `uv run ejemplos/prueba_langchain.py`.

### Modelos reales: Ollama y Gemini

| Alias | Responde |
|---|---|
| `chat-default` | Gemini; si falla, Ollama; si también falla, el mock |
| `gemini` | solo Gemini (Google AI Studio) |
| `ollama` | solo el modelo local de Ollama, sin costo |
| `mock` | el proveedor simulado (pruebas de carga) |

- **Ollama** corre en tu máquina, no en Compose: [instalarlo](https://ollama.com/download), dejar
  `ollama serve` corriendo y descargar el modelo una vez con `ollama pull llama3.2:1b` (1.3 GB).
  Las instancias lo alcanzan en `host.docker.internal:11434`. La primera petición carga el modelo
  y puede tardar casi un minuto (`OLLAMA_TIMEOUT_S=60`); después, unos segundos.
- **Gemini** necesita una clave de [Google AI Studio](https://aistudio.google.com/apikey) en
  `GEMINI_API_KEY` dentro de `.env` (nunca en el repo). Sin clave, el eslabón de Gemini se salta y
  `chat-default` responde con Ollama o el mock.

### Caché de respuestas (opcional)

Con `CACHE_TTL_S=300` en `.env` (y `docker compose up -d --wait gateway-1 gateway-2`), una petición
idéntica a otra del mismo equipo en los últimos 300 s recibe la misma respuesta sin llamar al
proveedor y sin cobrar; la respuesta trae `X-Gateway-Cache: hit`. Está apagada por defecto porque la
demo repite siempre el mismo mensaje. Decisión y mediciones: [ADR 0005](docs/adr/0005-cache-de-respuestas.md).

## Pruebas

Cada servicio en Python tiene sus tests (`uv run pytest` y `uv run ruff check .` dentro de
`gateway/`, `dashboard/`, `loadtest/` y `scripts/`); el CI los corre en cada PR. Con el sistema
levantado:

| Prueba | Comando | Qué demuestra |
|---|---|---|
| Carga con un nodo apagado (#20) | `uv run escenario.py` en `loadtest/` | el escenario del informe §9 en un comando: Locust por Nginx, `yb-node-2` apagado de t=40 a t=80, latencia por fase, tiempo de recuperación e integridad |
| Fallos de nodos (#18) | `uv run --directory scripts prueba_fallos.py` | un nodo: las escrituras vuelven sin 503 y el nodo queda sincronizado; dos nodos: el gateway falla cerrado (503) sin cobrar |
| Integridad (#19) | `uv run --directory scripts verificar_integridad.py` | sin sobregasto, `spent` = suma de costos, payload ⇔ éxito, y con `--respuestas` cada respuesta del cliente en la base |
| Concurrencia (#11) | `uv run --directory scripts prueba_concurrencia.py reservas` | N reservas simultáneas nunca superan el presupuesto |

### Resultados

| Criterio (informe §9) | Resultado |
|---|---|
| Disponibilidad | ~39 000 peticiones en 14 corridas de carga con `yb-node-2` apagado: 0 fallos, salvo 4 respuestas 503 con el plazo de reintentos anterior de 30 s (resuelto en #49) y un 502 de Nginx en una corrida. El tráfico vuelve a la base en 14–18 s, con el nodo todavía apagado |
| Sin sobregasto | el equipo de US$1 quedó en US$0.995355: la siguiente reserva ya no cabía y el gateway respondió 429 |
| Sin pérdida de datos | en cada corrida, éxitos en la base = respuestas 200 del cliente, sin reservas colgadas |
| Recuperación | el nodo vuelve sano 8–13 s después del `docker start` y sincronizado en 5–6 s más |
| Fail closed | con dos nodos caídos, 503 a los ~60 s (`DB_RETRY_DEADLINE`), sin cobrar ni registrar |

Detalle, mediciones y cómo reproducirlas: [`docs/pruebas.md`](docs/pruebas.md).

## Documentación

| Documento | Contenido |
|---|---|
| [`docs/arquitectura.md`](docs/arquitectura.md) | componentes, flujo de una petición con su SQL, comportamiento ante fallos, distribución de los datos |
| [`docs/modelo-datos.md`](docs/modelo-datos.md) | contrato de datos: tablas, sharding, sentencias, reintentos e idempotencia |
| [`docs/contrato-api.md`](docs/contrato-api.md) | contrato de la API: endpoints, errores, alias, regla de costo |
| [`docs/pruebas.md`](docs/pruebas.md) | pruebas de carga, fallos e integridad, con resultados |
| [`docs/sustentacion.md`](docs/sustentacion.md) | guion de la demo en vivo, plan B y preguntas de ensayo |
| [`docs/adr/`](docs/adr/README.md) | decisiones de diseño y desvíos del informe |
| [`ejemplos/`](ejemplos/README.md) | prueba a mano con LangChain: presupuesto y nodos apagados |
| `gateway/`, `dashboard/`, `loadtest/`, `scripts/`, `db/`, `infra/*` | un `README.md` por componente |

## Estado por etapa

| Etapa | Contenido | Estado |
|---|---|---|
| 0 · Contratos | modelo de datos y contrato de API acordados | completa |
| 1 · Base | clúster de 3 nodos + HAProxy; esqueleto del gateway y proveedor mock | completa |
| 2 · Modelo y gateway básico | esquema y datos de prueba; API keys y endpoint compatible con OpenAI | completa |
| 3 · Integración | reserva atómica y cierre; reintentos, dos instancias y Nginx | completa |
| 4 · Funcionalidades | consultas y dashboard; Ollama y Gemini con conmutación | completa |
| 5 · Pruebas | fallos de nodos, integridad, carga con Locust | completa |
| 6 · Cierre | documentación, video y ensayos de sustentación | pendiente |

Los issues de cada etapa están en los
[milestones](https://github.com/samcastroca/congenial-octo-guacamole/milestones).

## Equipo

| Integrante | Frente |
|---|---|
| [@LuisCastillo04](https://github.com/LuisCastillo04) | Datos e infraestructura: YugabyteDB, HAProxy, modelo y distribución de datos, pruebas de fallos |
| [@samcastroca](https://github.com/samcastroca) | Aplicación e IA: gateway FastAPI, proveedores LLM, Nginx, dashboard, pruebas de carga |

Cómo contribuir: [`CONTRIBUTING.md`](CONTRIBUTING.md).
