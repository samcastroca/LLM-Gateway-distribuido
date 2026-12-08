# Modelo de datos (contrato entre frentes)

> Contrato de datos (issue #1). Todo cambio de tabla, columna, restricción o sentencia pasa primero
> por este archivo, en un PR que apruebe el otro integrante. `db/schema.sql` (#7) y
> `db/queries/` (#11) lo implementan al pie de la letra.

Las tablas salen del informe (§7) y las sentencias del flujo de una petición (§5.2). Todo lo que
sigue se validó contra un nodo de YugabyteDB `2025.2.9.1` (PostgreSQL 15): DDL, cada sentencia
con psycopg tal como está escrita aquí, y una ráfaga de 60 reservas concurrentes.

## Convenciones

| Tema | Regla |
|---|---|
| Dinero | `NUMERIC(20,12)` en **USD** (`budget`, `spent`, `estimated_cost`, `cost`). Nunca `float`. |
| Precios | `NUMERIC(12,6)` en **USD por millón de tokens** (como los publican los proveedores). |
| Costo de una petición | `(tokens_entrada × input_usd_per_mtok + tokens_salida × output_usd_per_mtok) / 1 000 000` |
| Período | `DATE` con el primer día del mes en UTC (`2026-12-01`). |
| Identificadores | `UUID`. `request_id` lo genera el gateway y es el `X-Request-Id` del contrato de API. |
| Fragmentación | Toda PK declara `HASH` de forma explícita y cada tabla fija su número de tablets ([Distribución](#distribución-tablets-e-índices)). |
| Parámetros | Formato de psycopg, `%(nombre)s`: el gateway y `db/queries/*.sql` usan el texto tal cual. |

Un precio con 6 decimales por tokens enteros, dividido por 10⁶, da exactamente 12 decimales. Así
ninguna operación de dinero redondea: `spent` cuadra **exactamente** con la suma de los costos
registrados, y #19 puede comparar con `=`. El gateway calcula con `decimal.Decimal`, nunca con
`float`.

## Tablas

### `teams`

| Columna | Tipo | Nulo | Por defecto | Contenido |
|---|---|---|---|---|
| `team_id` | `UUID` | no | `gen_random_uuid()` | identificador del equipo |
| `name` | `TEXT` | no | | nombre corto, único (`soporte`) |
| `monthly_budget` | `NUMERIC(20,12)` | no | | presupuesto mensual en USD; con él se abre cada período |
| `created_at` | `TIMESTAMPTZ` | no | `now()` | |

- PK `(team_id HASH)`.
- `UNIQUE (name)`; `CHECK (monthly_budget >= 0)`.

### `api_keys`

| Columna | Tipo | Nulo | Por defecto | Contenido |
|---|---|---|---|---|
| `key_hash` | `TEXT` | no | | SHA-256 de la clave completa, 64 caracteres hexadecimales en minúscula |
| `team_id` | `UUID` | no | | equipo dueño de la clave |
| `key_prefix` | `TEXT` | no | | primeros 14 caracteres de la clave (`sk-gw-` y 8 aleatorios, no secretos), para reconocerla al revocar |
| `status` | `TEXT` | no | `'active'` | `active` o `revoked` |
| `created_at` | `TIMESTAMPTZ` | no | `now()` | |
| `revoked_at` | `TIMESTAMPTZ` | sí | | momento de la revocación |

- PK `(key_hash HASH)`: autenticar es una lectura puntual por PK, sin índice secundario.
- `FOREIGN KEY (team_id) REFERENCES teams`.
- `CHECK (key_hash ~ '^[0-9a-f]{64}$')`, `CHECK (status IN ('active','revoked'))`,
  `CHECK ((status = 'revoked') = (revoked_at IS NOT NULL))`.
- La clave en texto plano nunca llega a la base.
- Formato de la clave: `sk-gw-` seguido de 43 caracteres base64url, 256 bits de `secrets` (49 en
  total). La crean y la revocan `scripts/generar_api_key.py` (#8) y la página «API keys» del dashboard
  ([#58](#administración-de-api-keys-58)).

### `team_usage` — tabla crítica

| Columna | Tipo | Nulo | Por defecto | Contenido |
|---|---|---|---|---|
| `team_id` | `UUID` | no | | equipo |
| `period` | `DATE` | no | | primer día del mes (UTC) |
| `budget` | `NUMERIC(20,12)` | no | | presupuesto del período, copiado de `teams.monthly_budget` al abrirlo |
| `spent` | `NUMERIC(20,12)` | no | `0` | gasto del período: costos reales cerrados más reservas abiertas |

- PK `(team_id HASH, period ASC)`: cada equipo cae en un tablet por hash y, dentro del equipo,
  los períodos quedan ordenados.
- `FOREIGN KEY (team_id) REFERENCES teams`. La reserva no cambia `team_id`, así que no paga la
  verificación de la FK.
- `CHECK (EXTRACT(DAY FROM period) = 1)`, `CHECK (budget >= 0)`, `CHECK (spent >= 0)`.
- No hay `CHECK (spent <= budget)`: lo garantizan la reserva condicional y la regla de costo del
  contrato de API (el costo real nunca supera el estimado). Si un proveedor violara esa regla, el
  cierre debe registrar el gasto real igualmente, no perderlo. #19 lo detecta.

### `model_prices`

| Columna | Tipo | Nulo | Por defecto | Contenido |
|---|---|---|---|---|
| `provider` | `TEXT` | no | | `mock`, `ollama`, `gemini` |
| `model` | `TEXT` | no | | nombre real del modelo en ese proveedor |
| `input_usd_per_mtok` | `NUMERIC(12,6)` | no | | USD por millón de tokens de entrada |
| `output_usd_per_mtok` | `NUMERIC(12,6)` | no | | USD por millón de tokens de salida |
| `updated_at` | `TIMESTAMPTZ` | no | `now()` | |

- PK `((provider, model) HASH)`: el gateway busca el precio del modelo que respondió con una
  lectura puntual.
- `CHECK (input_usd_per_mtok >= 0)`, `CHECK (output_usd_per_mtok >= 0)`. Ollama (local) va a `0`.
- Las filas están en `db/seed.sql` (#8): `mock-1`, `llama3.2:1b` (Ollama) y
  `gemini-3.5-flash-lite`. Las cadenas de alias del gateway (#16) usan exactamente esos nombres.
- Un precio se cambia **sin tráfico**. Una petición reservada con el precio viejo cierra con el
  nuevo; si el precio sube entre la reserva y el cierre, el costo real puede superar lo reservado
  y romper la cota superior del contrato de API.

### `request_logs` — metadatos de cada petición

| Columna | Tipo | Nulo | Por defecto | Contenido |
|---|---|---|---|---|
| `request_id` | `UUID` | no | | `X-Request-Id` de la petición |
| `team_id` | `UUID` | no | | equipo (columna aparte, no parte de la PK) |
| `period` | `DATE` | no | | período de `team_usage` al que se cargó la reserva |
| `model_alias` | `TEXT` | no | | alias que pidió el cliente (`chat-default`, `mock`) |
| `status` | `TEXT` | no | | ver [Estados](#estados-de-una-petición) |
| `provider` | `TEXT` | sí | | proveedor que respondió; solo en `success` |
| `model` | `TEXT` | sí | | modelo real que respondió; solo en `success` |
| `prompt_tokens` | `INTEGER` | no | `0` | `usage.prompt_tokens` del proveedor |
| `completion_tokens` | `INTEGER` | no | `0` | `usage.completion_tokens` del proveedor |
| `estimated_cost` | `NUMERIC(20,12)` | no | | costo estimado: lo reservado o, en un 429, lo que se negó |
| `cost` | `NUMERIC(20,12)` | no | `0` | costo real cobrado; `0` salvo en `success` |
| `attempts` | `SMALLINT` | no | `0` | proveedores intentados (1 = sin conmutación) |
| `latency_ms` | `INTEGER` | sí | | latencia total en el gateway hasta antes del cierre; nula mientras está `reserved` |
| `error` | `TEXT` | sí | | resumen de los fallos de la cadena en `provider_error` |
| `created_at` | `TIMESTAMPTZ` | no | `now()` | momento de la reserva o del rechazo |

- PK `(request_id HASH)`: los registros se reparten por petición, no por equipo, así un equipo con
  mucho tráfico no concentra la carga en un solo tablet.
- `CHECK (status IN ('reserved','success','provider_error','rejected_budget'))`.
- `CHECK (status <> 'success' OR (provider IS NOT NULL AND model IS NOT NULL))`.
- `CHECK (status = 'success' OR cost = 0)`.
- `CHECK` de no negativos en `estimated_cost`, `cost`, tokens, `attempts` y `latency_ms`.
- Sin clave foránea a `teams` (ver [Decisiones](#decisiones)).
- Índice `request_logs_created_at_idx` sobre `(created_at DESC) INCLUDE (team_id, status,
  provider, latency_ms, cost)`, para las series de tiempo del dashboard (ver
  [Distribución](#distribución-tablets-e-índices)).

### `request_payloads` — textos de cada petición (fragmentación vertical)

| Columna | Tipo | Nulo | Por defecto | Contenido |
|---|---|---|---|---|
| `request_id` | `UUID` | no | | mismo `request_id` que en `request_logs` |
| `messages` | `JSONB` | no | | arreglo `messages` de la petición, tal cual |
| `response` | `TEXT` | no | | `choices[0].message.content` de la respuesta; si el modelo pidió herramientas (#62), el JSON `{"content", "tool_calls"}` |

- PK `(request_id HASH)`: la misma clave de fragmentación que `request_logs`.
- Solo existe para las peticiones `success`, y se escribe en la misma transacción del cierre.
- Sin clave foránea a `request_logs` (ver [Decisiones](#decisiones)).
- El dashboard (#15) nunca lee esta tabla.

### Estados de una petición

| `status` | Lo escribe | HTTP | `cost` | Payload | Efecto en `spent` |
|---|---|---|---|---|---|
| `reserved` | la reserva | (en curso) | `0` | no | `+ estimated_cost` |
| `success` | el cierre | 200 | real | sí | `− estimated_cost + cost` |
| `provider_error` | la liberación | 502 | `0` | no | `− estimated_cost` (neto 0) |
| `rejected_budget` | el rechazo | 429 | `0` | no | ninguno |

Una fila que sigue en `reserved` después de terminada la petición es una **reserva no cerrada**: el
gateway cayó entre la reserva y el cierre, o respondió 503 porque no pudo cerrar. La reserva queda
retenida a propósito, porque no se sabe si el proveedor llegó a cobrar: puede provocar algún 429 de
más, pero nunca un sobregasto. Nada la libera de forma automática; #19 la reporta.

## Distribución: tablets e índices

Sin `SPLIT`, el clúster crea **un solo tablet por tabla** (`ysql_num_tablets=1`) y solo lo divide
cuando crece, con umbrales que la demo nunca alcanza. Por eso cada tabla fija su número de tablets
en `db/schema.sql`:

| Tabla | PK (fragmentación) | Tablets | Por qué |
|---|---|---|---|
| `teams`, `api_keys`, `model_prices` | `HASH` | 3 | uno por nodo: el líder de cada tablet queda en un nodo distinto |
| `team_usage` | `team_id HASH, period ASC` | 3 | reparte entre los nodos las filas calientes (la reserva) de equipos distintos |
| `request_logs` | `request_id HASH` | 6 | dos por nodo: si cae uno, sus dos líderes se reparten uno a cada sobreviviente y la carga sigue pareja |
| `request_payloads` | `request_id HASH` | 6 | la tabla más pesada en bytes; mismo criterio que `request_logs` |

Medido en el clúster de 3 nodos: los líderes quedan repartidos uno por nodo en las tablas de 3
tablets y dos por nodo en las de 6, con las otras dos réplicas de cada tablet en los nodos
restantes. 6000 registros de **un mismo equipo** cayeron 990–1037 en cada uno de los 6 tablets de
`request_logs`: un equipo con mucho tráfico no carga un solo nodo. Con `docker stop yb-node-2`,
a los 5 s sus dos líderes ya estaban en los otros nodos (3 y 3); al encenderlo, en 10 s el master
le devolvió dos (2, 2, 2).

**Índice `request_logs_created_at_idx`** — `(created_at DESC) INCLUDE (team_id, status, provider,
latency_ms, cost)`:

- Sirve a las series de tiempo del dashboard (#15): peticiones por minuto, latencia y errores de la
  última hora, de todos los equipos o de uno (el filtro por equipo se evalúa sobre el índice). Las
  dos formas se resuelven con un `Index Only Scan`, sin leer la tabla (comprobado en
  [#15](#consultas-del-dashboard-15)).
- Es por rango (`DESC`) y no por `HASH`, porque un índice hash no sirve para rangos de fechas.
- Costo: cada reserva escribe también una entrada del índice, y el cierre la actualiza (cambian
  columnas incluidas). Como las fechas crecen siempre, las escrituras caen en el último tablet del
  índice (punto caliente). A este volumen no importa, y YugabyteDB divide el tablet si crece. Con
  mucho más tráfico, la alternativa sería un índice con un prefijo de *bucket*
  (`yb_hash_code(request_id) % n`) que reparta las escrituras, a cambio de consultas más
  complejas.
- No hay índice `(team_id, created_at)`: concentraría todas las escrituras de un equipo en un
  mismo tablet, justo lo que evita la PK por `request_id`.

### Consultas del dashboard (#15)

Viven en [`db/queries/dashboard/`](../db/queries/dashboard/). Cada archivo dice qué devuelve, sus
parámetros y sus columnas; la lista está en [`db/README.md`](../db/README.md#consultas-del-dashboard-queriesdashboard).

- **Ninguna lee `request_payloads`** (fragmentación vertical). Un test lo comprueba.
- **Las series de tiempo leen solo el índice.** `peticiones.sql`, `latencia.sql` y `errores.sql`
  se resuelven con un `Index Only Scan` de `request_logs_created_at_idx`. La ventana
  (`created_at >= now() - ...`) es el rango del índice, y el filtro por equipo se evalúa en el
  almacenamiento (`Storage Filter`). Llevan un hint, como las sentencias del flujo.
- **Lo que cuestan.** Con 3702 peticiones en la última hora, cada una tardó entre 5 y 11 ms. El
  costo crece con las filas de la ventana: con la carga de #20 (cientos por segundo), una hora
  son cientos de miles de entradas. Si el panel se vuelve lento, se acorta la ventana o se
  espacia el refresco.
- `gasto.sql` recorre `teams` y `team_usage` completas a propósito: tienen una fila por equipo.

**Estado de los nodos.** Medido con `docker stop yb-node-2`:

| Fuente | Cuándo refleja el nodo apagado | Cuánto tarda mientras el nodo no responde |
|---|---|---|
| `yb_tablet_metadata` (líder y réplicas de cada tablet) | al instante: el nodo queda con 0 líderes | 0.01 s |
| `yb_servers_metrics` | al instante: `status = 'ERROR'` | unos 5 s, hasta que vence la llamada al nodo |
| `yb_servers()` | a los 60 s deja de listarlo: el master lo da por muerto tras 60 s sin latidos | 0.03 s |
| API HTTP del master (`:7000/api/v1/tablet-servers`) | `ALIVE` con 0 líderes hasta los 60 s; después `DEAD` | 1.5 s |

`nodos.sql` combina las tres primeras fuentes:
- el nodo apagado pasa a `sin respuesta` al instante;
- a los 60 s pasa a `caído`;
- unos 4 s después de encenderlo vuelve a `vivo`, con sus líderes.

La API HTTP del master no agrega nada, así que el dashboard no la necesita. Mientras el nodo no
responde, la consulta tarda unos 5 s. Además, la conexión del dashboard puede cortarse una vez
cuando cae el nodo al que la mandó HAProxy.

**El 503 no queda en la base.** Cuando el gateway responde 503, es porque la base no respondió:

- **Antes de la reserva:** no queda ninguna fila. Solo se ve en las respuestas del gateway.
- **En el cierre:** la petición queda en `reserved`. `errores.sql` la cuenta como `no_cerradas`
  cuando pasa de `no_cerrada_s` segundos, junto con las de una instancia que se cayó a mitad de
  una petición.

### Administración de API keys (#58)

La página «API keys» del dashboard (protegida con `DASHBOARD_ADMIN_PASSWORD`) usa las sentencias de
[`db/queries/claves/`](../db/queries/claves/). Hace lo mismo que `generar_api_key.py`: genera la
clave en el dashboard, la muestra una sola vez y la base recibe solo su SHA-256 y su prefijo.

| Archivo | Qué hace | Plan |
|---|---|---|
| `equipos.sql` | `team_id` y nombre de cada equipo | recorre `teams` (una fila por equipo) |
| `listar.sql` | cada clave con equipo, prefijo, estado y fechas; nunca la clave | recorre `api_keys` (una fila por clave) |
| `crear.sql` | `INSERT INTO api_keys (key_hash, team_id, key_prefix) … RETURNING key_prefix` | escritura por PK |
| `revocar.sql` | `UPDATE api_keys SET status = 'revoked', revoked_at = now() WHERE key_hash = … AND status = 'active' RETURNING key_prefix` | lectura por PK (con hint); 0 filas: ya estaba revocada |

`listar.sql` devuelve `key_hash` para revocar sin ambigüedad (dos claves podrían compartir prefijo),
pero la página no lo muestra. El hash no es secreto: no permite reconstruir la clave.

### Revisión con datos reales (#11)

Medido con [`scripts/prueba_concurrencia.py`](../scripts/prueba_concurrencia.py) en el clúster de
3 nodos (una laptop con 8 CPU), con el flujo completo: reserva, latencia simulada del proveedor
(0–20 ms) y cierre o liberación.

**`request_logs` se reparte parejo.** En cada corrida, las filas cayeron entre 15.8 % y 17.9 % en
cada uno de los 6 tablets (ideal: 16.7 %), aunque vinieran de un solo equipo.

**La fila del equipo es un punto de serialización, por diseño.** Todas las reservas, cierres y
liberaciones de un equipo actualizan la misma fila de `team_usage`. Eso es lo que impide el
sobregasto: la base las aplica de a una. El costo es un techo de peticiones por equipo, y en
YugabyteDB ese techo **baja** cuando sube la concurrencia sobre la misma fila:

| Equipos | Conexiones | Peticiones completas por segundo (varias corridas) |
|---|---|---|
| 1 | 1 | 23–32 |
| 1 | 2 | 23–41 |
| 1 | 5 | 13–28 |
| 1 | 20 | 4–10 |
| 1 | 60 | 1–6, con cierres que agotan 30 s de reintentos |
| 6 | 6 (una por equipo) | 58–84 |
| 6 | 12 (dos por equipo) | 34–60 |
| 30 | 30 (una por equipo) | 78–99 |

- **Por qué baja.** En *read committed*, cuando una sentencia encuentra la fila bloqueada, espera.
  Cuando el dueño confirma, YugabyteDB despierta a todas las que esperaban. Una gana; las demás
  reinician la sentencia con una pausa, y vuelven a competir. PostgreSQL, en cambio, revisa la fila
  nueva sin reiniciar. Pasa igual con un `UPDATE` suelto a un solo tablet (185/s con 1 conexión,
  18/s con 20), con `SELECT ... FOR UPDATE` y con *advisory locks*: no es un efecto de la reserva
  con registro (ADR 0004).
- **Distintos equipos sí escalan**, hasta el techo del clúster en esta máquina: entre 60 y 100
  peticiones completas por segundo. Los nodos no saturan la CPU (55–75 % de un núcleo cada uno),
  y desde dentro de la red de Docker los números son iguales.
- **Recomendación para el gateway (#12).** No mandar a la base más de **una sentencia a la vez por
  equipo** en cada instancia: un `asyncio.Lock` por `team_id` alrededor de la reserva, el cierre y
  la liberación, nunca de la llamada al proveedor. Con 2 instancias, un equipo queda en unas
  25–40 peticiones por segundo y no frena a los demás. El candado coordina, no guarda datos: el
  gateway sigue sin estado. Sin él, la prueba de carga contra un solo equipo (informe §9) caería a
  unas pocas peticiones por segundo.
- **Alternativa descartada:** repartir el presupuesto de un equipo en *k* filas (por ejemplo
  `budget / k` cada una) para dividir la contención. Sigue sin sobregasto, pero un 429 puede
  llegar con saldo repartido entre filas que por separado no alcanzan, cambia la reserva del
  informe (Figura 2) y complica la verificación de #19. No hace falta a este volumen.

**Abrir muchas conexiones a la vez es lento.** Al abrir 60 conexiones YSQL simultáneas, varias
tardaron más de 3 s: cada una arranca un proceso en el nodo y carga el catálogo. El pool del
gateway debe abrirse al arrancar, no bajo carga.

**Sin los hints, la reserva leía la tabla entera.** `team_usage` tiene una fila por equipo y mes, y
con las estadísticas al día (`reltuples` = 1) el planificador estimaba más barato recorrerla
completa que entrar por la clave: un `Seq Scan` que lee los 3 tablets en cada reserva, cierre y
liberación, y cruza lecturas con las escrituras de otros equipos. En la demo hay 3 equipos, así
que pasaría siempre. Por eso las sentencias fijan el plan ([Planes](#planes-lectura-por-clave-primaria)).

## Flujo y sentencias

Parámetros de las sentencias:

| Parámetro | Tipo | Origen |
|---|---|---|
| `key_hash` | `text` | SHA-256 hexadecimal de la clave del encabezado `Authorization` |
| `request_id` | `uuid` | generado por el gateway (`X-Request-Id`) |
| `team_id` | `uuid` | resultado de la autenticación |
| `period` | `date` | primer día del mes en UTC, calculado **una vez** por petición |
| `model_alias` | `text` | campo `model` de la petición |
| `estimated_cost` | `numeric` | regla de costo de [`contrato-api.md`](contrato-api.md) |
| `provider`, `model` | `text` | proveedor y modelo real que respondió |
| `prompt_tokens`, `completion_tokens` | `int` | `usage` de la respuesta del proveedor |
| `cost` | `numeric` | costo real, con la fórmula de [Convenciones](#convenciones) |
| `attempts` | `int` | proveedores intentados |
| `latency_ms` | `int` | latencia total en el gateway |
| `error` | `text` | resumen de los fallos de la cadena |
| `messages` | `jsonb` | arreglo `messages` de la petición (en psycopg, `Jsonb(...)`) |
| `response` | `text` | contenido de la respuesta |

Pasos (informe §5.2):

1. **Autenticación**: si no devuelve filas → 401.
2. **Reserva**: 1 fila → reservada. 0 filas → **abrir período** y repetir la reserva una vez;
   si vuelve a dar 0 filas → **rechazo** y 429.
3. Llamada a los proveedores (sin base de datos).
4. **Cierre** si un proveedor respondió → 200. **Liberación** si todos fallaron → 502.

Cada sentencia está en [`db/queries/`](../db/queries/), un archivo por sentencia y con el texto
idéntico al de esta sección (lo comprueba `scripts/tests/test_flujo.py`). El flujo completo, con
los reintentos de abajo, está implementado como referencia en
[`scripts/flujo.py`](../scripts/flujo.py).

### 1. Autenticación

```sql
/*+ IndexScan(api_keys api_keys_pkey) */
SELECT team_id
FROM   api_keys
WHERE  key_hash = %(key_hash)s
  AND  status   = 'active';
```

### Precio del modelo

Antes de reservar, el gateway lee el precio de cada modelo real que puede responder (#12; con la
cadena de #16, uno por eslabón). Usa esos mismos precios para estimar la reserva y para el costo
real del cierre: un cambio de precio en medio de una petición no la afecta.

```sql
/*+ IndexScan(model_prices model_prices_pkey) */
SELECT input_usd_per_mtok, output_usd_per_mtok
FROM   model_prices
WHERE  provider = %(provider)s
  AND  model    = %(model)s;
```

Sin fila es un error de configuración (el alias apunta a un modelo sin precio): el gateway no
reserva ni llama al proveedor.

### 2. Reserva atómica

Una sola sentencia: el `UPDATE` condicional del informe, y en la misma sentencia el registro de la
petición en estado `reserved` ([ADR 0004](adr/0004-reserva-con-registro.md)). Si el `UPDATE` no
toca ninguna fila, el `INSERT` no inserta nada.

```sql
/*+ IndexScan(team_usage team_usage_pkey) */
WITH reserva AS (
    UPDATE team_usage
    SET    spent = spent + %(estimated_cost)s
    WHERE  team_id = %(team_id)s
      AND  period  = %(period)s
      AND  spent + %(estimated_cost)s <= budget
    RETURNING team_id, period
)
INSERT INTO request_logs (request_id, team_id, period, model_alias, status, estimated_cost)
SELECT %(request_id)s, team_id, period, %(model_alias)s, 'reserved', %(estimated_cost)s
FROM   reserva
RETURNING request_id;
```

Dos instancias que reservan a la vez para el mismo equipo compiten por la misma fila de
`team_usage`. La base serializa los dos `UPDATE`, y el segundo evalúa la condición sobre el `spent`
que dejó el primero, así que nunca se aprueban juntos dos gastos que superen el presupuesto.

### 2b. Abrir el período

Solo cuando la reserva devolvió 0 filas: crea la fila del mes si aún no existe. Es idempotente.

```sql
/*+ IndexScan(teams teams_pkey) */
INSERT INTO team_usage (team_id, period, budget, spent)
SELECT team_id, %(period)s, monthly_budget, 0
FROM   teams
WHERE  team_id = %(team_id)s
ON CONFLICT (team_id, period) DO NOTHING;
```

### 2c. Rechazo por presupuesto (429)

```sql
INSERT INTO request_logs (request_id, team_id, period, model_alias, status,
                          estimated_cost, latency_ms)
VALUES (%(request_id)s, %(team_id)s, %(period)s, %(model_alias)s, 'rejected_budget',
        %(estimated_cost)s, %(latency_ms)s);
```

### 4a. Cierre (200): una transacción

```sql
BEGIN;

/*+ IndexScan(request_logs request_logs_pkey) NestLoop(c u) IndexScan(u team_usage_pkey) */
-- (1) el log pasa de reserved a success y spent se ajusta con la estimación guardada en el log
WITH cierre AS (
    UPDATE request_logs
    SET    status            = 'success',
           provider          = %(provider)s,
           model             = %(model)s,
           prompt_tokens     = %(prompt_tokens)s,
           completion_tokens = %(completion_tokens)s,
           cost              = %(cost)s,
           attempts          = %(attempts)s,
           latency_ms        = %(latency_ms)s
    WHERE  request_id = %(request_id)s
      AND  status     = 'reserved'
    RETURNING team_id, period, estimated_cost, cost
)
UPDATE team_usage AS u
SET    spent = u.spent - c.estimated_cost + c.cost
FROM   cierre AS c
WHERE  u.team_id = c.team_id
  AND  u.period  = c.period
RETURNING u.spent;
-- 0 filas: la petición ya estaba cerrada (ver Reintentos) → ROLLBACK

-- (2) los textos, en la misma transacción
INSERT INTO request_payloads (request_id, messages, response)
VALUES (%(request_id)s, %(messages)s, %(response)s);

COMMIT;
```

El ajuste usa el `estimated_cost` guardado en la reserva, no un valor que vuelva a mandar el
gateway. Si falla el `INSERT` del payload, la transacción entera se deshace: el log sigue en
`reserved` y `spent` no cambia (demostrado en la validación).

### 4b. Liberación (502): una sentencia

```sql
/*+ IndexScan(request_logs request_logs_pkey) NestLoop(l u) IndexScan(u team_usage_pkey) */
WITH liberacion AS (
    UPDATE request_logs
    SET    status     = 'provider_error',
           attempts   = %(attempts)s,
           latency_ms = %(latency_ms)s,
           error      = %(error)s
    WHERE  request_id = %(request_id)s
      AND  status     = 'reserved'
    RETURNING team_id, period, estimated_cost
)
UPDATE team_usage AS u
SET    spent = u.spent - l.estimated_cost
FROM   liberacion AS l
WHERE  u.team_id = l.team_id
  AND  u.period  = l.period
RETURNING u.spent;
```

### Consultar una petición

Se usa para resolver un error ambiguo (ver abajo):

```sql
/*+ IndexScan(request_logs request_logs_pkey) */
SELECT status
FROM   request_logs
WHERE  request_id = %(request_id)s;
```

### Caché de respuestas

Opcional (#24, [ADR 0005](adr/0005-cache-de-respuestas.md)): solo con `CACHE_TTL_S > 0` en el
gateway. Tabla `response_cache`, PK `(cache_key HASH)`, 3 tablets; `cache_key` es el SHA-256 de la
petición normalizada (alias, mensajes, límite de salida, `temperature`, `top_p`, `stop`).

Antes de reservar, el gateway busca la respuesta:

```sql
/*+ IndexScan(response_cache response_cache_pkey) */
SELECT provider, model, response, finish_reason, prompt_tokens, completion_tokens
FROM   response_cache
WHERE  cache_key  = %(cache_key)s
  AND  expires_at > now();
```

Un acierto sigue el flujo normal (reserva y cierre) con `provider = 'cache'`, el modelo que dio la
respuesta original, sus tokens, `cost = 0` y `attempts = 0`: no se llama a ningún proveedor. Así
siguen valiendo todas las reglas de #19 (`success` ⇔ payload, `cost <= estimated_cost`, `spent` =
Σ costos).

### Caché: guardar una respuesta

Tras el cierre de una respuesta de un proveedor real, el gateway la guarda (idempotente; si falla,
la petición no falla):

```sql
INSERT INTO response_cache (cache_key, model_alias, provider, model, response, finish_reason,
                            prompt_tokens, completion_tokens, expires_at)
VALUES (%(cache_key)s, %(model_alias)s, %(provider)s, %(model)s, %(response)s, %(finish_reason)s,
        %(prompt_tokens)s, %(completion_tokens)s, now() + make_interval(secs => %(ttl_s)s))
ON CONFLICT (cache_key) DO UPDATE
SET    model_alias       = EXCLUDED.model_alias,
       provider          = EXCLUDED.provider,
       model             = EXCLUDED.model,
       response          = EXCLUDED.response,
       finish_reason     = EXCLUDED.finish_reason,
       prompt_tokens     = EXCLUDED.prompt_tokens,
       completion_tokens = EXCLUDED.completion_tokens,
       created_at        = now(),
       expires_at        = EXCLUDED.expires_at;
```

Las filas vencidas no se borran: la siguiente escritura de la misma clave las reemplaza y la lectura
las ignora.

### Planes: lectura por clave primaria

Las sentencias que leen o actualizan por clave llevan en la primera línea un *hint* de
[pg_hint_plan](https://docs.yugabyte.com/preview/explore/query-1-performance/pg-hint-plan/), que
viene activado en YugabyteDB: `IndexScan(tabla índice_pkey)` y, en el cierre y la liberación,
`NestLoop` para entrar a `team_usage` con el equipo y el período que devuelve el log. Así el plan
no depende del tamaño de las tablas ([por qué](#revisión-con-datos-reales-11)). Para que funcione:

- El hint debe ser el **primer comentario** de la consulta. Detrás de un comentario `--`, se
  ignora; por eso en `db/queries/` va antes del encabezado.
- En PostgreSQL sin la extensión es un comentario más.

`scripts/explicar_sentencias.py` corre `EXPLAIN (ANALYZE, DIST)` de cada sentencia dentro de una
transacción que se deshace. Sale con error si alguna usa `Seq Scan`. Resultado, igual con tablas
diminutas que con miles de filas:

| Sentencia | Lecturas | Escrituras |
|---|---|---|
| autenticación | `api_keys_pkey`, 1 fila | — |
| precio del modelo | `model_prices_pkey`, 1 fila | — |
| abrir período | `teams_pkey`, 1 fila | `team_usage` |
| reserva | `team_usage_pkey`, 1 fila | `team_usage`, `request_logs` y su índice |
| rechazo | — | `request_logs` y su índice |
| cierre (1) | `request_logs_pkey` y `team_usage_pkey`, 1 fila cada una | `request_logs`, su índice y `team_usage` |
| cierre (2) | — | `request_payloads` |
| liberación | `request_logs_pkey` y `team_usage_pkey`, 1 fila cada una | `request_logs`, su índice y `team_usage` |
| consultar petición | `request_logs_pkey`, 1 fila | — |
| buscar en la caché | `response_cache_pkey`, 1 fila | — |
| guardar en la caché | — | `response_cache` |

## Reintentos e idempotencia

Un error es **ambiguo** cuando la conexión se corta sin saber si hubo `COMMIT`. Pasa, por ejemplo,
cuando se apaga el nodo al que HAProxy había enviado la conexión. Cada sentencia se puede reintentar
sin cobrar dos veces:

| Sentencia | Reintento tras un error ambiguo |
|---|---|
| Autenticación, consultar petición | lecturas: se repiten sin más |
| Reserva | primero **consultar la petición**. Si existe en `reserved`, la reserva anterior se confirmó y se sigue adelante. Si no existe, se repite la reserva; un `23505` en `request_logs_pkey` significa lo mismo (se confirmó). |
| Abrir período | idempotente (`ON CONFLICT DO NOTHING`) |
| Rechazo | un `23505` significa que ya estaba registrado |
| Cierre | si la sentencia (1) devuelve 0 filas, el cierre anterior se confirmó (el payload iba en la misma transacción): `ROLLBACK` y responder 200 con normalidad |
| Liberación | 0 filas: ya estaba liberada |

- Todas las sentencias de una petición usan el mismo `request_id` y el mismo `period`. El cierre y
  la liberación toman el período de la fila del log, así que una petición que cruza el cambio de mes
  ajusta la misma fila que reservó.
- Si el cierre no se puede confirmar después de los reintentos, el gateway responde 503 (fail
  closed) y la reserva queda en `reserved`.
- El aislamiento efectivo por defecto en YugabyteDB 2025.2 es *read committed* (verificado con
  `SHOW yb_effective_transaction_isolation_level`), con espera ante conflictos
  (`enable_wait_queues=true`). YSQL reintenta por su cuenta cada sentencia en conflicto, hasta
  `yb_max_query_layer_retries` = 60 veces; si no lo resuelve, el error llega al cliente.

### Errores que el gateway reintenta (#13)

Medidos con `scripts/prueba_concurrencia.py`: con contención sobre un equipo y apagando
`yb-node-2` en medio del flujo completo (cinco corridas de 45–60 s).

| Error | Cuándo apareció | ¿Se aplicó la sentencia? | Qué hacer |
|---|---|---|---|
| `40001` *could not serialize access due to concurrent update* o *Restart read required*, ambos con *(yb_max_query_layer_retries set to 60 are exhausted)* | 20 o más conexiones sobre la fila de un mismo equipo; también al apagar un nodo, con solo 4 | no | repetir la sentencia |
| `40P01` *deadlock detected* | no apareció; YugabyteDB lo documenta junto con `40001` | no | repetir |
| `57014` *canceling statement due to statement timeout* | solo si la conexión fija `statement_timeout` (la prueba usa 10 s): contención o nodo caído | no | repetir |
| `XX000` *GetTransactionStatus RPC (...) to `<ip>`:9100 timed out after 5.000s* | al apagar un nodo | incierto | repetir con la regla del error ambiguo |
| Sin SQLSTATE: *server closed the connection unexpectedly*, *consuming input failed* (`OperationalError`); también clase `08` y `57P01`–`57P03` | al apagar el nodo de esa conexión | incierto (ambiguo) | conexión nueva y regla del error ambiguo |
| Sin SQLSTATE: *connection timeout expired* (`ConnectionTimeout`), *connection failed* | al conectar mientras HAProxy aún no saca al nodo (≤ 3.5 s), o con muchas conexiones nuevas a la vez | no | conexión nueva |
| `23505` en `request_logs_pkey` | reintento de una reserva o un rechazo que ya se había confirmado | sí | no es un error: seguir (tabla anterior) |
| cualquier otro (`22xxx`, `23xxx`, `42xxx`...) | — | — | no reintentar: es un error de programación o de datos (500) |

- **Reintentar `XX000` es seguro aquí.** YugabyteDB aconseja no reintentar errores internos,
  porque no se sabe qué quedó aplicado. En este flujo cada escritura es idempotente por
  `request_id` y por la condición `status = 'reserved'` (ADR 0004), así que repetirla con la regla
  del error ambiguo nunca cobra dos veces. En una de las corridas, un `XX000` sin reintentar dejó
  la petición en `reserved`, y su estimación quedó retenida en `spent` (fail closed).
- **Plazo de los reintentos.** Al apagar un nodo, las escrituras se detuvieron unos **15 s** en
  todas las corridas (por ejemplo, de t=15 a 30 s y de t=8 a 23 s), mientras se movían los líderes de los tablets
  de transacciones que estaban en ese nodo. Al volver el nodo hubo otros ~10 s con menos
  peticiones por segundo, mientras los líderes regresan. Con un plazo de reintento menor, el
  gateway responde 503 durante la conmutación: es *fail closed*, correcto, pero visible en la demo.
  `flujo.py` reintenta hasta 30 s, con espera exponencial de 50 ms a 1 s. La medición formal con
  carga es la de #18.
- En las cinco corridas con un nodo apagado, todo resultado confirmado al cliente quedó en la base
  con su estado, `spent` cuadró exactamente con la suma de los costos y las reservas abiertas, y
  nunca superó el presupuesto, ni siquiera con el presupuesto agotándose durante la falla.

## Lo que comprueba la verificación de integridad (#19)

Por cada equipo y período, en cualquier momento:

```text
spent = Σ cost (status = 'success') + Σ estimated_cost (status = 'reserved')
spent ≤ budget
cost ≤ estimated_cost                          en cada fila 'success'
existe request_payloads  ⇔  status = 'success'
```

Al final de una prueba sin reservas abiertas, la primera igualdad se reduce a la del informe:
`spent` = suma de los costos registrados.

[`scripts/verificar_integridad.py`](../scripts/verificar_integridad.py) lo comprueba sobre una sola
foto de la base (`REPEATABLE READ`, solo lectura), así que sirve también con tráfico en curso.
Además comprueba:

- **sin reservas colgadas**: ninguna `reserved` de más de 120 s. Es una petición que el gateway no
  cerró, y su estimación queda retenida;
- **sin `request_id` duplicados**;
- **con el CSV de la prueba de carga** (una fila por respuesta, con `request_id` y `status`):
  - cada 200 es `success`, cada 429 `rejected_budget` y cada 502 `provider_error`;
  - ningún 503 es `success`;
  - los `success` de la ventana de la prueba son tantos como los 200.

## Decisiones

| Decisión | Por qué |
|---|---|
| El estado de los nodos se lee por SQL (`yb_servers()`, `yb_servers_metrics`, `yb_tablet_metadata`), sin la API HTTP del master | El dashboard usa una sola conexión, la misma de las demás consultas. La API del master no detecta antes un nodo apagado (tarda los mismos 60 s) y solo agrega otro puerto que exponer ([medido en #15](#consultas-del-dashboard-15)). |
| `budget` vive en `team_usage`, por período (`teams.monthly_budget` es el valor con que se abre cada mes) | La reserva compara y descuenta en **la misma fila**, así que el bloqueo de esa fila serializa las reservas concurrentes. Si el presupuesto se leyera de `teams`, la reserva tocaría otra fila sin bloquearla. Además, cada mes conserva su presupuesto. |
| `period` = primer día del mes (UTC), calculado por el gateway una vez por petición | Reserva, cierre y liberación caen en la misma fila aunque la petición cruce el cambio de mes. |
| Dinero en `NUMERIC(20,12)` USD y precios por millón de tokens en `NUMERIC(12,6)` | Es exacto y no redondea nunca (ver [Convenciones](#convenciones)). Con microdólares en `BIGINT` no se puede representar un token de un modelo barato: 1 token a 0.075 USD/M son 0.075 µUSD. |
| La reserva inserta el log en `reserved` en la misma sentencia | Hace seguros los reintentos tras un commit ambiguo y deja visible toda reserva no cerrada. [ADR 0004](adr/0004-reserva-con-registro.md). |
| `request_logs` y `request_payloads` sin claves foráneas | En PostgreSQL y YSQL, cada `INSERT` con FK bloquea (`FOR KEY SHARE`) la fila referida. Todas las peticiones de un equipo tomarían ese bloqueo sobre la misma fila de `teams`, y cada transacción de reserva y de cierre sumaría otro tablet. Los equipos no se borran (no hay interfaz de administración), el `team_id` sale de `api_keys`, que sí tiene FK, y #19 verifica la correspondencia logs ↔ payloads. |
| La partición por mes de `request_logs` queda **fuera** (opcional en el informe §6) | En YSQL, como en PostgreSQL, la PK de una tabla particionada debe incluir la columna de partición, y cada búsqueda por `request_id` sin el mes recorrería todas las particiones. Su ventaja, borrar meses viejos de un golpe, no se nota en una demo que dura horas. La fragmentación por hash ya reparte la carga. Si se agregara, sería `PARTITION BY LIST (period)` con PK `(request_id HASH, period)`. |
| API keys con SHA-256 sin sal, no con bcrypt o Argon2 | La sal y los hash lentos protegen contraseñas elegidas por personas, que se adivinan probando diccionarios. Una clave con 256 bits aleatorios no se puede adivinar ni probando. Además, el hash debe ser determinista para buscar la clave por PK en una lectura puntual; con sal habría que recorrer la tabla. |
| Estados `reserved`, `success`, `provider_error`, `rejected_budget` | Son los tres resultados que exige el contrato de API, más el estado transitorio de la reserva. |
| `SPLIT INTO n TABLETS` explícito en todas las tablas: 6 en las de logs, 3 en el resto | El clúster crea 1 tablet por tabla si no se indica, y la fragmentación horizontal no existiría a este volumen. Múltiplos de 3 para que los líderes queden parejos entre los nodos ([Distribución](#distribución-tablets-e-índices)). |
| Hints de pg_hint_plan en las sentencias que leen por clave | Con pocas filas, el planificador prefiere recorrer la tabla entera: la reserva leía los 3 tablets de `team_usage` en cada petición. El hint fija la lectura por clave sin depender de las estadísticas ([Planes](#planes-lectura-por-clave-primaria)). |
| Una sentencia a la vez por equipo en cada instancia del gateway (recomendación a #12) | En YugabyteDB, el ritmo de una fila muy disputada baja al subir la concurrencia (de 23–41 a 1–6 peticiones/s). Serializar en el gateway mantiene el techo de un equipo sin afectar a los demás ([Revisión](#revisión-con-datos-reales-11)). |
