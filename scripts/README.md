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

## Reserva, cierre y liberación (#11)

`flujo.py` es la implementación de referencia, síncrona, del flujo de una petición contra la base:
reserva (con apertura del período y rechazo), cierre en una transacción y liberación. Usa las
sentencias de [`db/queries/`](../db/queries/) sin cambios e incluye los reintentos del contrato:
clasifica cada error, rehace la conexión y resuelve los ambiguos consultando la petición. El
gateway (#12, #13) hace lo mismo con psycopg asíncrono.

### `prueba_concurrencia.py`

Usa su propia base, `prueba_concurrencia`, que crea la primera vez (`--recrear` la borra antes).
Cada corrida usa equipos nuevos y solo mira sus filas. Nunca toca la base del sistema.

```bash
# N conexiones a la vez contra UN equipo con presupuesto chico (criterio de #11)
uv run --directory scripts prueba_concurrencia.py reservas
uv run --directory scripts prueba_concurrencia.py reservas --costo-variable

# flujo completo durante un tiempo; con --apagar, detiene y vuelve a encender un nodo
uv run --directory scripts prueba_concurrencia.py --conexiones 6 ciclo --equipos 6 --duracion 60 \
    --apagar yb-node-2 --apagar-a 15 --encender-a 40
```

| Escenario | Qué comprueba |
|---|---|
| `reservas` | `spent <= budget` al final y en cada lectura de un hilo que lo vigila mientras corre; aprobadas × costo = `spent`; se aprueban todas las que caben y ni una más; un log por intento |
| `ciclo` | `verificar_integridad.py` sobre sus equipos, cruzado con cada resultado que vio el cliente; peticiones por segundo, segundo a segundo, y los errores de la base por paso y SQLSTATE |

Opciones comunes: `--conexiones` (60), `--port`, `--base`. Sale con `1` si alguna comprobación
falla.

### `explicar_sentencias.py`

`EXPLAIN (ANALYZE, DIST)` de cada sentencia de `db/queries/`, dentro de una transacción que se
deshace. Sale con `1` si alguna recorre una tabla completa (`Seq Scan`).

```bash
uv run --directory scripts explicar_sentencias.py --nueva   # tablas diminutas: el caso de la demo
uv run --directory scripts explicar_sentencias.py           # con los datos de prueba_concurrencia
uv run --directory scripts explicar_sentencias.py --dashboard   # series de tiempo del dashboard
```

Con `--dashboard` explica `peticiones.sql`, `latencia.sql` y `errores.sql` de
[`db/queries/dashboard/`](../db/queries/dashboard/), de todos los equipos y de uno. Sale con `1` si
alguna no se resuelve solo con el índice `request_logs_created_at_idx` (`Index Only Scan`).

## Fallos de nodos: `prueba_fallos.py` (#18)

Un solo comando corre los dos casos de fallo del informe (§8 y §9) y deja el clúster sano al
terminar. Necesita el sistema completo levantado (`docker compose up -d --wait`). Es Python, así que
corre igual desde PowerShell o Git Bash. Tarda unos 3 minutos.

```bash
uv run --directory scripts prueba_fallos.py              # los dos casos
uv run --directory scripts prueba_fallos.py un-nodo      # o uno solo: un-nodo, dos-nodos
```

| Caso | Qué hace | Qué comprueba |
|---|---|---|
| `un-nodo` | Apaga `yb-node-2` durante 40 s mientras 3 sondas reservan y cierran sin parar en su propia base (`prueba_fallos`) | HAProxy lo marca DOWN; las escrituras vuelven con el nodo apagado, sin ningún 503. Al encenderlo, consulta el clúster hasta verlo sincronizado: HAProxy UP, el master lo lista, el nodo responde por YSQL, no hay tablets sub-replicadas, todos los nodos tienen las mismas tablets y el nodo vuelve a tener líderes, en 3 lecturas seguidas. Al final, `verificar_integridad.py` sobre las sondas |
| `dos-nodos` | Crea una clave temporal para `soporte` y apaga `yb-node-2` y `yb-node-3` | `/health` y una petición real responden 503 con `x-should-retry: true`. Al restaurar, `spent` no cambió, la petición no dejó registro y el clúster queda sano. La clave se revoca siempre |

Si algo falla a mitad, el script enciende de todos modos los nodos que apagó y espera a que el
clúster esté sano. Los tiempos quedan en `scripts/results/fallos-<fecha>.json` y el resumen en
`.md`, listo para [`docs/pruebas.md`](../docs/pruebas.md). Esa carpeta no se versiona.

Salida: `0` si todo se cumplió, `1` si falló alguna comprobación (las nombra) y `2` si no pudo correr
(el clúster no estaba sano al empezar, o falta `docker`). Puede correr mientras corre Locust: sus
escrituras van a su propia base.

Opciones:

| Opción | Por defecto | Uso |
|---|---|---|
| `--nodo` | `yb-node-2` | el que se apaga |
| `--segundo` | `yb-node-3` | el otro, en `dos-nodos` |
| `--caido-s` | `40` | segundos apagado en `un-nodo`; más que la pausa de las escrituras (15–18 s) |
| `--sondas` | `3` | conexiones escribiendo |
| `--limite-s` | `300` | espera máxima para que el clúster vuelva |
| `--equipo` | `soporte` | equipo de la petición real |
| `--gateway` | `http://127.0.0.1:8080` | Nginx |
| `--haproxy-stats`, `--master` | `:8404`, `:7000` | de dónde lee el estado (`--master` debe ser un nodo que no se apaga) |

**Por qué «sincronizado» pide tanto.** Justo después de reiniciar dos nodos, el master puede
informar que no hay tablets sub-replicadas porque todavía no recibió los reportes de los nodos: en
una corrida, a los 14 s todo parecía sano y después aparecieron 2 tablets sin réplica, que el
clúster copió solo unos 3 minutos más tarde. Por eso el script también exige que los tres nodos
tengan la misma cantidad de tablets (con RF3, cada uno tiene una réplica de todas) y que el estado
se sostenga en 3 lecturas seguidas.

## Integridad: `verificar_integridad.py` (#19)

Se corre después de una prueba. Comprueba las reglas de
[`docs/modelo-datos.md`](../docs/modelo-datos.md#lo-que-comprueba-la-verificación-de-integridad-19)
sobre una sola foto de la base (`REPEATABLE READ`, solo lectura), así que también sirve con tráfico
en curso.

```bash
uv run --directory scripts verificar_integridad.py      # la base del sistema
uv run --directory scripts verificar_integridad.py --respuestas ../loadtest/results/respuestas.csv
```

| Verificación | Falla cuando |
|---|---|
| `spent <= budget` | un equipo gastó más que su presupuesto en un período |
| `spent` = Σ `cost` (success) + Σ `estimated_cost` (reserved) | se cobró algo sin registro, o hay registros de un período sin fila en `team_usage` |
| `cost <= estimated_cost` | un cierre cobró más de lo reservado |
| sin reservas colgadas | queda una `reserved` de más de `--no-cerrada-s` segundos (120): el gateway no cerró esa petición, por ejemplo por un 503 en el cierre. Su estimación sigue en `spent`, así que no es dinero perdido |
| payload ⇔ `success` | falta un payload, o sobra |
| sin `request_id` duplicados | nunca debería: la PK lo impide, pero se comprueba igual |
| con `--respuestas`: cada respuesta está en la base | un 200 que no quedó `success`, un 429 que no quedó `rejected_budget`, un 502 que no quedó `provider_error`, o un 503 que quedó `success` |
| con `--respuestas`: éxitos = respuestas 200 | la base tiene más o menos `success` que respuestas 200, en los equipos y la ventana de la prueba |

El CSV de respuestas lleva una fila por petición:
- `request_id`: la cabecera `X-Request-Id` de la respuesta;
- `status`: el código HTTP, o 0 si no hubo respuesta;
- las demás columnas se ignoran.

La ventana de la prueba es la de esas respuestas, con 60 s de margen a cada lado, o la que se fije
con `--desde` y `--hasta`. `--equipo` limita las cuentas a un equipo (se puede repetir).

**Locust tiene que dejar terminar las peticiones en vuelo al acabar (`--stop-timeout`).** Si las
corta, el gateway las registra como `success`, pero el cliente nunca ve el 200: en una prueba
medida, 18 de 559.

Salida:
- `0` si todo cuadra;
- `1` si falla alguna verificación, y las nombra;
- `2` si no pudo verificar: sin conexión, CSV ilegible o un equipo que no existe.

`prueba_concurrencia.py ciclo` corre estas mismas verificaciones sobre sus equipos.

## Tests

```bash
cd scripts
uv run pytest                           # unitarios: claves, sentencias = contrato, errores
YSQL_PRUEBAS_PORT=15433 uv run pytest   # además, de punta a punta contra el clúster
uv run ruff check . && uv run ruff format --check .
```

Los de punta a punta (`tests/conftest.py`) crean una base por módulo con el esquema y el seed y
la borran al terminar. Cubren:

- el script de claves;
- el límite exacto del presupuesto;
- la idempotencia de cada paso;
- la atomicidad del cierre, cuando falla el payload y cuando se cierra la conexión a mitad;
- una carrera de 50 conexiones;
- las consultas del dashboard (`test_dashboard.py`), contra peticiones con fechas conocidas: cada
  resultado se compara con el calculado en Python, y se revisa el plan de las series;
- `verificar_integridad.py` (`test_verificar_integridad.py`): una base consistente, hecha con el
  flujo real, pasa; y cada fila alterada a propósito hace fallar su verificación.

`prueba_fallos.py` apaga contenedores, así que su ciclo no corre en pytest:
`test_prueba_fallos.py` prueba sus partes sin nodos (el estado de HAProxy, la pausa de las
escrituras, cuándo el clúster está sano). El ciclo se corre a mano y su salida va en el PR.

En el CI corren solo los unitarios, porque allí no hay clúster.
