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
  total). La crea y la revoca `scripts/generar_api_key.py` (#8).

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
| `response` | `TEXT` | no | | `choices[0].message.content` de la respuesta |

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
  dos formas se resuelven con un `Index Only Scan`, sin leer la tabla.
- Es por rango (`DESC`) y no por `HASH`, porque un índice hash no sirve para rangos de fechas.
- Costo: cada reserva escribe también una entrada del índice, y el cierre la actualiza (cambian
  columnas incluidas). Como las fechas crecen siempre, las escrituras caen en el último tablet del
  índice (punto caliente). A este volumen no importa, y YugabyteDB divide el tablet si crece. Con
  mucho más tráfico, la alternativa sería un índice con un prefijo de *bucket*
  (`yb_hash_code(request_id) % n`) que reparta las escrituras, a cambio de consultas más
  complejas.
- No hay índice `(team_id, created_at)`: concentraría todas las escrituras de un equipo en un
  mismo tablet, justo lo que evita la PK por `request_id`.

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

### 1. Autenticación

```sql
SELECT team_id
FROM   api_keys
WHERE  key_hash = %(key_hash)s
  AND  status   = 'active';
```

### 2. Reserva atómica

Una sola sentencia: el `UPDATE` condicional del informe, y en la misma sentencia el registro de la
petición en estado `reserved` ([ADR 0004](adr/0004-reserva-con-registro.md)). Si el `UPDATE` no
toca ninguna fila, el `INSERT` no inserta nada.

```sql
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
SELECT status
FROM   request_logs
WHERE  request_id = %(request_id)s;
```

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
  `SHOW yb_effective_transaction_isolation_level`). En la ráfaga de validación, 60 reservas
  concurrentes contra la misma fila no devolvieron ningún error.
- La lista de códigos SQLSTATE que el gateway debe reintentar (#13) la entrega #11 en esta sección,
  medida con el clúster de 3 nodos.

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

## Decisiones

| Decisión | Por qué |
|---|---|
| `budget` vive en `team_usage`, por período (`teams.monthly_budget` es el valor con que se abre cada mes) | La reserva compara y descuenta en **la misma fila**, así que el bloqueo de esa fila serializa las reservas concurrentes. Si el presupuesto se leyera de `teams`, la reserva tocaría otra fila sin bloquearla. Además, cada mes conserva su presupuesto. |
| `period` = primer día del mes (UTC), calculado por el gateway una vez por petición | Reserva, cierre y liberación caen en la misma fila aunque la petición cruce el cambio de mes. |
| Dinero en `NUMERIC(20,12)` USD y precios por millón de tokens en `NUMERIC(12,6)` | Es exacto y no redondea nunca (ver [Convenciones](#convenciones)). Con microdólares en `BIGINT` no se puede representar un token de un modelo barato: 1 token a 0.075 USD/M son 0.075 µUSD. |
| La reserva inserta el log en `reserved` en la misma sentencia | Hace seguros los reintentos tras un commit ambiguo y deja visible toda reserva no cerrada. [ADR 0004](adr/0004-reserva-con-registro.md). |
| `request_logs` y `request_payloads` sin claves foráneas | En PostgreSQL y YSQL, cada `INSERT` con FK bloquea (`FOR KEY SHARE`) la fila referida. Todas las peticiones de un equipo tomarían ese bloqueo sobre la misma fila de `teams`, y cada transacción de reserva y de cierre sumaría otro tablet. Los equipos no se borran (no hay interfaz de administración), el `team_id` sale de `api_keys`, que sí tiene FK, y #19 verifica la correspondencia logs ↔ payloads. |
| La partición por mes de `request_logs` queda **fuera** (opcional en el informe §6) | En YSQL, como en PostgreSQL, la PK de una tabla particionada debe incluir la columna de partición, y cada búsqueda por `request_id` sin el mes recorrería todas las particiones. Su ventaja, borrar meses viejos de un golpe, no se nota en una demo que dura horas. La fragmentación por hash ya reparte la carga. Si se agregara, sería `PARTITION BY LIST (period)` con PK `(request_id HASH, period)`. |
| API keys con SHA-256 sin sal, no con bcrypt o Argon2 | La sal y los hash lentos protegen contraseñas elegidas por personas, que se adivinan probando diccionarios. Una clave con 256 bits aleatorios no se puede adivinar ni probando. Además, el hash debe ser determinista para buscar la clave por PK en una lectura puntual; con sal habría que recorrer la tabla. |
| Estados `reserved`, `success`, `provider_error`, `rejected_budget` | Son los tres resultados que exige el contrato de API, más el estado transitorio de la reserva. |
| `SPLIT INTO n TABLETS` explícito en todas las tablas: 6 en las de logs, 3 en el resto | El clúster crea 1 tablet por tabla si no se indica, y la fragmentación horizontal no existiría a este volumen. Múltiplos de 3 para que los líderes queden parejos entre los nodos ([Distribución](#distribución-tablets-e-índices)). |
