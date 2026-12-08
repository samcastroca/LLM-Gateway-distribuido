# db

Responsable: @LuisCastillo04. Contrato en [`docs/modelo-datos.md`](../docs/modelo-datos.md).

- `schema.sql`: tablas, PK, tablets e índices (#7)
- `seed.sql`: equipos, precios y datos de prueba (#8)
- `queries/`: las sentencias del flujo de una petición (#11) y consultas del dashboard (#15)

La carpeta se monta de solo lectura en cada nodo de YugabyteDB (`/home/yugabyte/db`), así los
archivos se ejecutan con el `ysqlsh` del propio nodo y una ruta relativa. El mismo comando sirve en
PowerShell y en Git Bash.

## Aplicar el esquema

Desde la raíz del repo, con el clúster levantado (`docker compose up -d --wait`):

```bash
docker exec yb-node-1 bin/ysqlsh -h yb-node-1 -v ON_ERROR_STOP=1 -f db/schema.sql
```

Cualquier nodo vivo sirve: si `yb-node-1` está apagado, usar `yb-node-2` en los dos lugares.

En el nodo de desarrollo (ADR 0002):

```bash
docker compose --profile dev up -d --wait yb-dev
docker exec yb-dev bin/ysqlsh -h yb-dev -v ON_ERROR_STOP=1 -f db/schema.sql
```

El esquema es **idempotente** (`IF NOT EXISTS`): se puede aplicar las veces que haga falta. La
segunda vez solo avisa que cada tabla ya existe. No modifica tablas existentes: si una tabla cambia
de forma, hay que recrearla, porque `CREATE TABLE IF NOT EXISTS` no la altera. Para empezar de
cero, borrar los datos con `docker compose down -v`.

## Cargar los datos de prueba

Después del esquema, en el mismo nodo:

```bash
docker exec yb-node-1 bin/ysqlsh -h yb-node-1 -v ON_ERROR_STOP=1 -f db/seed.sql
```

También es idempotente, y se aplica en una sola transacción. Qué deja:

| Tabla | Filas | Si ya existen |
|---|---|---|
| `teams` | `soporte` (US$50), `marketing` (US$20), `herramientas-internas` (US$1, el de la demo) | no se tocan: se conserva un presupuesto ajustado a mano |
| `team_usage` | el mes actual (UTC) de cada equipo, con `spent = 0` | se conservan, con su gasto |
| `model_prices` | `mock / mock-1`, `ollama / llama3.2:1b`, `gemini / gemini-3.5-flash-lite` | se actualizan: el seed es la fuente de los precios |

| Modelo | Entrada (USD por millón) | Salida (USD por millón) | Por qué |
|---|---|---|---|
| `mock-1` | 1 | 10 | Ficticio, en números redondos para calcular a mano. Una respuesta del mock (50 tokens de salida) cuesta unos US$0.0005, así que el US$1 de `herramientas-internas` alcanza para unas 2 000. Con el límite de salida por defecto (512), cada reserva retiene unos US$0.005: caben unas 190 abiertas a la vez. |
| `llama3.2:1b` | 0 | 0 | Corre en local, sin costo. Es chico (1.3 GB) para convivir con el clúster en un equipo. |
| `gemini-3.5-flash-lite` | 0.30 | 2.50 | Precio estándar publicado (diciembre de 2026), con los tokens de razonamiento incluidos en la salida. Es estable, tiene nivel gratuito y no tiene fecha de retiro. |

Para agregar un modelo o cambiar un precio, editar `seed.sql` y volver a aplicarlo, **sin tráfico**
([por qué](../docs/modelo-datos.md#model_prices)). Las API keys no están en el seed: se crean con
[`scripts/generar_api_key.py`](../scripts/README.md).

La demo agota el presupuesto de `herramientas-internas`. Para repetirla desde cero:
`docker compose down -v`, `docker compose up -d --wait`, el esquema, el seed y claves nuevas.

## Sentencias del flujo: `queries/`

Una sentencia por archivo, con el texto idéntico al contrato
([«Flujo y sentencias»](../docs/modelo-datos.md#flujo-y-sentencias)). Las ejecuta la aplicación,
con parámetros de psycopg (`%(nombre)s`), no `ysqlsh`.

| Archivo | Paso | Resultado |
|---|---|---|
| `authenticate.sql` | 1. autenticación | 0 filas → 401 |
| `reserve.sql` | 2. reserva atómica | 1 fila → reservada; 0 → `open_period.sql` y repetir una vez |
| `open_period.sql` | 2b. abrir el mes del equipo | idempotente |
| `reject.sql` | 2c. rechazo por presupuesto | 429 |
| `settle.sql` + `settle_payload.sql` | 4a. cierre, **en una transacción** | 200; 0 filas en `settle.sql` → ya estaba cerrada |
| `release.sql` | 4b. liberación | 502; 0 filas → ya estaba liberada |
| `find_request.sql` | resolver un error ambiguo | estado de la petición |

La primera línea de las que leen por clave es un *hint* de pg_hint_plan y tiene que quedar primera
([por qué](../docs/modelo-datos.md#planes-lectura-por-clave-primaria)).

Las pruebas viven en [`scripts/`](../scripts/README.md):

- `prueba_concurrencia.py`: carrera de reservas sin sobregasto, y el flujo completo con un nodo apagado.
- `explicar_sentencias.py`: el `EXPLAIN (ANALYZE, DIST)` de cada sentencia.
- `flujo.py`: la implementación de referencia con los reintentos.

## Consultas del dashboard: `queries/dashboard/`

Las usa el panel de Streamlit (#17), con parámetros de psycopg (`%(nombre)s`). Cada archivo empieza
diciendo qué devuelve, con sus parámetros y sus columnas. Ninguna lee `request_payloads`.

| Archivo | Qué muestra | Parámetros |
|---|---|---|
| `gasto.sql` | gasto de cada equipo en el período frente a su presupuesto | `period` |
| `peticiones.sql` | peticiones por ventana de tiempo, por estado (con su código HTTP) y por proveedor | `minutos`, `paso_s`, `team_id` |
| `latencia.sql` | p50 y p95 de las exitosas por ventana, por proveedor y en total | `minutos`, `paso_s`, `team_id` |
| `errores.sql` | 200, 429, 502, en curso y no cerradas por ventana, con sus porcentajes | `minutos`, `paso_s`, `no_cerrada_s`, `team_id` |
| `nodos.sql` | estado de cada nodo (`vivo`, `sin respuesta`, `caído`), con sus líderes y réplicas | ninguno |
| `tablets.sql` | líder y réplicas de cada tablet | ninguno |

Con `team_id` en `NULL` se ven todos los equipos. Peticiones por minuto de la última hora:
`minutos = 60` y `paso_s = 60`.

```python
sql = Path("db/queries/dashboard/peticiones.sql").read_text(encoding="utf-8")
filas = conn.execute(sql, {"minutos": 60, "paso_s": 60, "team_id": None}).fetchall()
```

El dashboard debe tener en cuenta tres cosas, medidas en
[`docs/modelo-datos.md`](../docs/modelo-datos.md#consultas-del-dashboard-15):

- El 503 no queda en la base. Si ocurre en el cierre, la petición aparece como `no_cerradas` en
  `errores.sql`.
- Con un nodo apagado, `nodos.sql` tarda unos 5 s hasta que el master lo da por muerto.
- Al caer un nodo, la conexión del dashboard puede cortarse una vez: hay que reconectar.

Planes de las series: `uv run --directory scripts explicar_sentencias.py --dashboard`.

## Qué crea

| Tabla | PK | Tablets | Contenido |
|---|---|---|---|
| `teams` | `team_id HASH` | 3 | equipos y presupuesto mensual |
| `api_keys` | `key_hash HASH` | 3 | hash SHA-256 de cada clave y su estado |
| `team_usage` | `team_id HASH, period ASC` | 3 | presupuesto y gasto por equipo y mes (la fila de la reserva) |
| `model_prices` | `(provider, model) HASH` | 3 | precio por millón de tokens de cada modelo |
| `request_logs` | `request_id HASH` | 6 | metadatos de cada petición (fragmentación horizontal) |
| `request_payloads` | `request_id HASH` | 6 | textos de cada petición (fragmentación vertical) |

Más el índice `request_logs_created_at_idx` para las series de tiempo del dashboard. El porqué de
cada número de tablets y del índice está en
[`docs/modelo-datos.md`](../docs/modelo-datos.md#distribución-tablets-e-índices).

## Ver la distribución

Tablets de una tabla, con su rango de hash, el nodo líder y los seguidores:

```bash
M=yb-node-1:7100,yb-node-2:7100,yb-node-3:7100
docker exec yb-node-1 bin/yb-admin -master_addresses $M list_tablets ysql.yugabyte request_logs 0 include_followers
```

```
Tablet-UUID  Range                         Leader-IP       Followers
59cad808...  hash_split: [0x0000, 0x2AA9]  yb-node-1:9100  yb-node-2:9100,yb-node-3:9100
9f2e8c80...  hash_split: [0x2AAA, 0x5554]  yb-node-1:9100  yb-node-2:9100,yb-node-3:9100
5526ec08...  hash_split: [0x5555, 0x7FFF]  yb-node-3:9100  yb-node-2:9100,yb-node-1:9100
8f5869d7...  hash_split: [0x8000, 0xAAA9]  yb-node-3:9100  yb-node-1:9100,yb-node-2:9100
bf8ac109...  hash_split: [0xAAAA, 0xD554]  yb-node-2:9100  yb-node-1:9100,yb-node-3:9100
68c713b0...  hash_split: [0xD555, 0xFFFF]  yb-node-2:9100  yb-node-3:9100,yb-node-1:9100
```

A qué tablet va cada fila: `yb_hash_code` de la PK, comparado con esos rangos.

```sql
SELECT request_id, yb_hash_code(request_id) FROM request_logs LIMIT 5;
```

También en la UI del master: <http://localhost:7000> → *Tables* → `request_logs`.
