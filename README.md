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
  horizontal, replicación y fragmentación vertical, con evidencia del clúster.

El modelo de datos está en [`docs/modelo-datos.md`](docs/modelo-datos.md) y la API, en
[`docs/contrato-api.md`](docs/contrato-api.md).

## Cómo levantarlo

Requisitos: Docker con Compose (unos 6 GB de memoria para los contenedores),
[uv](https://docs.astral.sh/uv/), y opcionalmente Ollama.

```bash
cp .env.example .env       # completar GEMINI_API_KEY si se usa Gemini
docker compose up -d --build --wait   # 3 nodos de YugabyteDB, HAProxy, dos gateways, Nginx y dashboard
docker compose ps
docker exec yb-node-1 bin/ysqlsh -h yb-node-1 -v ON_ERROR_STOP=1 -f db/schema.sql   # tablas
docker exec yb-node-1 bin/ysqlsh -h yb-node-1 -v ON_ERROR_STOP=1 -f db/seed.sql     # equipos y precios
```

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

## Estado por etapa

| Etapa | Contenido | Estado |
|---|---|---|
| 0 · Contratos | modelo de datos y contrato de API acordados | completa |
| 1 · Base | clúster de 3 nodos + HAProxy; esqueleto del gateway y proveedor mock | completa |
| 2 · Modelo y gateway básico | esquema y datos de prueba; API keys y endpoint compatible con OpenAI | completa |
| 3 · Integración | reserva atómica y cierre; reintentos, dos instancias y Nginx | completa |
| 4 · Funcionalidades | consultas y dashboard; Ollama y Gemini con conmutación | pendiente |
| 5 · Pruebas | fallos de nodos, integridad, carga con Locust | pendiente |
| 6 · Cierre | documentación, video y ensayos de sustentación | pendiente |

Los issues de cada etapa están en los
[milestones](https://github.com/samcastroca/congenial-octo-guacamole/milestones).

## Equipo

| Integrante | Frente |
|---|---|
| [@LuisCastillo04](https://github.com/LuisCastillo04) | Datos e infraestructura: YugabyteDB, HAProxy, modelo y distribución de datos, pruebas de fallos |
| [@samcastroca](https://github.com/samcastroca) | Aplicación e IA: gateway FastAPI, proveedores LLM, Nginx, dashboard, pruebas de carga |

Cómo contribuir: [`CONTRIBUTING.md`](CONTRIBUTING.md).
