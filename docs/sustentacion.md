# Sustentación

> La sustentación vale el 50 % de la nota y evalúa explicar el flujo de datos y la arquitectura.
> Ambos integrantes deben dominar el sistema completo. Se completa en la Etapa 6 (#22, #23).

## Guion de la demo en vivo

El escenario del informe §9 en unos 6 minutos. Lo corre un integrante y el otro narra con el
dashboard en pantalla. **Video de respaldo:**
[`demo-llm-gateway.mp4`](https://github.com/samcastroca/congenial-octo-guacamole/releases/download/demo-2026-12-08/demo-llm-gateway.mp4)
(release [`demo-2026-12-08`](https://github.com/samcastroca/congenial-octo-guacamole/releases/tag/demo-2026-12-08)).

### Antes de la sustentación (30 min antes)

La demo gasta el presupuesto de US$1 de `herramientas-internas`, así que se empieza desde cero
(~3 min). Desde la raíz del repo:

```bash
docker compose down -v                       # borra los datos de pruebas anteriores
docker compose up -d --build --wait          # 3 nodos, HAProxy, dos gateways, Nginx, dashboard
docker exec yb-node-1 bin/ysqlsh -h yb-node-1 -v ON_ERROR_STOP=1 -f db/schema.sql
docker exec yb-node-1 bin/ysqlsh -h yb-node-1 -v ON_ERROR_STOP=1 -f db/seed.sql
ollama serve                                 # en otra terminal, si no está corriendo
```

Comprobar:

- [ ] `docker compose ps`: todo `healthy`.
- [ ] <http://localhost:8501>: los tres nodos en 🟢 `vivo`; gasto de `herramientas-internas` en US$ 0.
- [ ] Una petición a Ollama para cargar el modelo (la primera tarda hasta un minuto):
      `export API_KEY=$(uv run --directory scripts generar_api_key.py crear soporte)` y el comando del
      paso 5.
- [ ] Pestañas abiertas: dashboard, <http://localhost:8404> (HAProxy) y <http://localhost:7000>
      (master de YugabyteDB). Una terminal en `loadtest/`.
- [ ] El video de respaldo descargado en la máquina.

### Los 5 pasos (informe §9)

**Arranque (narrar mientras):** en `loadtest/`, `uv run escenario.py`. Ese comando crea una clave de
`herramientas-internas`, lanza la carga y apaga y enciende `yb-node-2` solo, a los 40 y 80 s.

| # | Momento | Qué se ve en el dashboard | Qué decir |
|---|---|---|---|
| 1 | t = 0–40 s | barras verdes (200) en las dos instancias; latencia estable; el gasto de `herramientas-internas` sube | Locust manda peticiones sin pausa por Nginx a `gateway-1` y `gateway-2`. Cada una reserva su costo con una sola sentencia condicional sobre `team_usage` antes de llamar al proveedor (reserva atómica, ADR 0004) |
| 2 | t = 40 s: `docker stop yb-node-2` | durante ~15 s los paneles avisan «la base no responde» y no hay barras; después, `yb-node-2` en 🟠 `sin respuesta` con 0 líderes, y los otros dos con más | se perdió un nodo de tres: cada tablet conserva 2 réplicas (mayoría Raft) y elige líder en el resto. La pausa es la reubicación de los líderes de los tablets de transacciones. El gateway no responde 503: reintenta hasta 60 s |
| 3 | t ≈ 55 s en adelante | vuelven las barras con el nodo **todavía apagado**; la latencia sube un momento y vuelve a la base | disponibilidad con un nodo caído. Ninguna petición falló: las que estaban en vuelo esperaron y se cerraron. Si el presupuesto se agota, aparecen barras amarillas (429): el gateway rechaza sin llamar al proveedor |
| 4 | t = 80 s: `docker start yb-node-2` | `yb-node-2` vuelve a 🟢 `vivo` y recupera líderes | el nodo conserva sus datos en su volumen y se pone al día; el master le devuelve líderes |
| 5 | al terminar | en «Éxitos por proveedor», una barra de `ollama` (y de `gemini`) | petición real de punta a punta (comando abajo) |

Al terminar, `escenario.py` imprime el resumen: peticiones por código, recuperación y la
**verificación de integridad**. Mostrar las líneas `spent <= budget` (sin sobregasto) y
`éxitos en la base = respuestas 200` (sin pérdida de datos): son la respuesta a la pregunta problema.

**Paso 5, petición real con Ollama** (con la clave de `soporte` creada antes):

```bash
uv run --no-project --with openai python -c "
import os; from openai import OpenAI
c = OpenAI(base_url='http://localhost:8080/v1', api_key=os.environ['API_KEY'])
r = c.chat.completions.create(model='ollama', messages=[{'role': 'user', 'content': 'Responde en español, en una frase: ¿qué es Raft?'}], max_tokens=80)
print(r.model, r.choices[0].message.content, r.usage)"
```

Con `model='chat-default'` responde Gemini (si hay `GEMINI_API_KEY`), y si falla, Ollama o el mock.

### Plan B

| Si falla | Qué hacer |
|---|---|
| el clúster no queda `healthy` o la máquina va lenta | mostrar el video de respaldo y narrar con la misma tabla |
| Ollama no responde o tarda | `model='chat-default'` (Gemini) o `model='mock'`; explicar la conmutación con el registro (`attempts`) |
| el dashboard no carga | `escenario.py` imprime todo el resumen; mostrar `docs/pruebas.md` y las capturas de `docs/img/dashboard/` |
| `herramientas-internas` ya no tiene saldo | `uv run escenario.py --equipo marketing` |
| se cae el wifi (Gemini) | nada: Gemini es el primer eslabón de `chat-default` y la cadena pasa a Ollama |

Los números de referencia para comparar están en [`pruebas.md`](pruebas.md): recuperación de 14–18 s,
0 fallos, integridad TODO OK.

## Cómo ensayar

Cada ensayo dura ~45 min y sigue este orden:

1. **Sam explica el frente de datos** (10 min, sin mirar notas): clúster y replicación, distribución
   de los datos, reserva atómica y cierre, comportamiento ante fallos. Luis interrumpe con las
   preguntas de [Frente de datos](#frente-de-datos-lo-explica-sam).
2. **Luis explica el frente de aplicación** (10 min): flujo de una petición en el gateway, regla de
   costo, proveedores y conmutación, reintentos, Nginx, dashboard y prueba de carga. Sam pregunta con
   [Frente de aplicación](#frente-de-aplicación-lo-explica-luis).
3. **Demo en vivo** con el [guion](#guion-de-la-demo-en-vivo), cronometrada; quien no la corre, la narra.
4. **Registro**: cada pregunta que no salió fluida queda como duda en el
   [registro](#registro-de-ensayos), con quién la cierra y cómo. Se cierran antes del siguiente
   ensayo.

Las respuestas modelo de abajo son la referencia para corregir, no para leer en voz alta: cada una
enlaza a la evidencia del repo, por si el jurado pide el dato.

## Preguntas de ensayo y respuestas modelo

Cada uno debe poder responder las del frente que **no** desarrolló. Se agregan durante todo el
proyecto, cada vez que una revisión de PR deja una duda.

### Frente de datos (lo explica Sam)

**¿Por qué la reserva no puede ser un `SELECT` seguido de un `UPDATE`?**
Entre la lectura y la escritura, otra instancia puede leer el mismo saldo; las dos aprueban y el
equipo gasta de más. La reserva compara y descuenta en una sola sentencia condicional
(`UPDATE … WHERE spent + costo <= budget`): la base bloquea la fila y la segunda sentencia evalúa la
condición sobre el `spent` que dejó la primera. Cero filas actualizadas → 429.
([modelo-datos](modelo-datos.md#2-reserva-atómica))

**¿Qué es un commit ambiguo y por qué la reserva deja el log en `reserved` en la misma sentencia?**
Se corta la conexión después del `COMMIT` y antes de la respuesta (pasa al apagar el nodo): el
gateway no sabe si la reserva ocurrió. Si el `UPDATE` también inserta el log `reserved` con el
`request_id`, el gateway lo averigua leyendo esa fila, y repetir la reserva choca con la PK
(`23505`): reintentar nunca cobra dos veces y toda reserva no cerrada queda a la vista.
([ADR 0004](adr/0004-reserva-con-registro.md))

**¿Por qué `budget` vive en `team_usage` y no solo en `teams`?**
Para que la reserva compare y descuente en la misma fila, la que la base bloquea: eso serializa las
reservas concurrentes del equipo. Si el presupuesto se leyera de `teams`, la reserva tocaría otra
fila sin bloquearla. Además, cada mes conserva su presupuesto. ([Decisiones](modelo-datos.md#decisiones))

**¿Cómo se demuestra que el cierre es atómico?**
El cierre es una transacción: log `reserved` → `success`, ajuste de `spent` e `INSERT` en
`request_payloads`. La prueba de #11 hace fallar el `INSERT` del payload a propósito y comprueba que
no queda ni el log en `success` ni el ajuste. La verificación de integridad exige además
payload ⇔ `success` en cada corrida. ([pruebas](pruebas.md))

**¿Por qué `request_logs` se fragmenta por `request_id` y no por equipo?**
Con PK hash por equipo, todo el tráfico de un equipo caería en un solo tablet (y un solo líder): un
equipo con mucho tráfico cargaría un nodo. Por `request_id`, 6000 registros de un mismo equipo
cayeron 990–1037 en cada uno de los 6 tablets. ([Distribución](modelo-datos.md#distribución-tablets-e-índices))

**¿Qué gana la fragmentación vertical `request_logs` / `request_payloads`?**
Los metadatos ligeros (equipo, modelo, tokens, costo, latencia) quedan separados de los textos: el
dashboard nunca lee `request_payloads` (lo comprueba un test), el acceso a los textos sensibles se
puede restringir y los textos pueden borrarse antes que los datos de costo.

**¿Por qué cada tabla declara `SPLIT INTO n TABLETS` y por qué 6 en `request_logs`?**
Sin `SPLIT`, el clúster crea un solo tablet por tabla y la fragmentación horizontal no existiría a
este volumen. 3 tablets = un líder por nodo; 6 en los logs = dos por nodo, así si cae uno sus dos
líderes van uno a cada sobreviviente y la carga sigue pareja.

**¿Por qué el índice de fechas es por rango y no `HASH`, y qué punto caliente crea?**
Un índice hash no sirve para rangos de fechas, que es lo que piden las series del dashboard. Como las
fechas siempre crecen, las escrituras del índice caen en su último tablet (punto caliente); a este
volumen no importa y YugabyteDB lo divide si crece. Con mucho más tráfico: un prefijo de *bucket*.

**¿Por qué `request_logs` no tiene clave foránea a `teams`?**
Cada `INSERT` con FK bloquea (`FOR KEY SHARE`) la fila referida: todas las peticiones de un equipo
competirían por la fila de `teams` y cada transacción tocaría un tablet más. El `team_id` sale de
`api_keys`, que sí tiene FK, y la integridad se verifica en #19.

**¿Por qué el dinero lleva 12 decimales y los precios van por millón de tokens?**
Un precio con 6 decimales por tokens enteros, dividido por 10⁶, da exactamente 12 decimales: ninguna
operación redondea y `spent` cuadra **exactamente** con la suma de costos (#19 compara con `=`).
`NUMERIC`, nunca `float`. Con microdólares en entero no se puede representar un token barato.

**¿Por qué basta SHA-256 sin sal para las API keys, si para contraseñas se usa bcrypt?**
La sal y los hash lentos protegen contraseñas elegidas por personas, que se adivinan con
diccionarios. Una clave de 256 bits aleatorios no se adivina. Y el hash debe ser determinista para
buscar la clave por PK en una lectura puntual; con sal habría que recorrer la tabla.

**¿Por qué las sentencias llevan un hint de pg_hint_plan, si la PK ya tiene índice?**
Con pocas filas y estadísticas al día, el planificador estimaba más barato recorrer `team_usage`
entera: la reserva leía los 3 tablets en cada petición. El hint fija la lectura por clave sin
depender de las estadísticas. ([Planes](modelo-datos.md#planes-lectura-por-clave-primaria))

**¿Qué hace HAProxy que el driver no haga solo?**
Es un punto de entrada único: el gateway y el dashboard se conectan a `haproxy:5433` sin conocer los
nodos, y HAProxy chequea cada nodo y saca de rotación al que cae, así las conexiones nuevas van a uno
vivo. El driver de PostgreSQL solo conoce un host.

**¿Cuánto tarda HAProxy en sacar de rotación un nodo apagado y de qué parámetros depende?**
Medido: 3.5 s. Chequeo `pgsql-check` cada 1 s (`inter 1s`), cada 500 ms tras el primer fallo
(`fastinter`), y 2 fallos seguidos lo marcan DOWN (`fall 2`); 2 éxitos lo vuelven UP (`rise 2`).
([infra/haproxy](../infra/haproxy/README.md))

**¿Qué pasa con una tablet cuyo líder estaba en el nodo que se apagó?**
Sus otras dos réplicas siguen siendo mayoría en Raft (2 de 3) y eligen un líder nuevo: a los ~5 s
los dos líderes de `request_logs` del nodo apagado ya estaban en los otros dos (3 y 3). Al
encenderlo, el master le devuelve líderes (2, 2, 2).

**¿Cuánto se detienen las escrituras al apagar un nodo y por qué tardan más que una escritura suelta?**
11–18 s en casi todas las corridas (una vez ~30 s). La reserva y el cierre son transacciones
distribuidas: dependen también de los tablets de estado de transacciones, cuyos líderes tienen que
moverse, y de vencer las llamadas al nodo caído. ([Plazo de reintentos](pruebas.md#plazo-de-reintentos-49))

**¿Qué errores devuelve la base cuando se apaga un nodo, y por qué es seguro reintentar incluso un `XX000`?**
`40001` (conflicto), `57014` (`statement_timeout`), `XX000` (RPC al nodo caído que vence) y
conexiones cortadas. El `XX000` es ambiguo, pero cada escritura del flujo es idempotente por
`request_id` y por la condición `status = 'reserved'`: repetirla nunca cobra dos veces.
([Errores](modelo-datos.md#errores-que-el-gateway-reintenta-13))

**¿Por qué el sistema es CP y no AP? ¿Qué ve un cliente cuando caen dos nodos?**
Exceder un presupuesto es gastar dinero real: ante una partición, es preferible rechazar a aprobar
sin poder registrar. Con dos nodos caídos no hay mayoría y no hay escrituras: el gateway reintenta
hasta su plazo y responde **503** `database_unavailable` (medido: 59.9 s), sin cobrar ni registrar.
([ADR 0001](adr/0001-yugabytedb-cp.md))

**¿Cómo sabe la prueba de fallos que un nodo quedó sincronizado, y no solo encendido?**
Exige, en 3 lecturas seguidas: HAProxy UP, el master lo lista, responde por YSQL, no hay tablets
sub-replicadas, los tres nodos tienen la misma cantidad de tablets y el nodo volvió a tener líderes.
Justo después de reiniciar, el master puede no haber recibido los reportes y parecer sano antes de
tiempo. ([scripts](../scripts/README.md#fallos-de-nodos-prueba_fallospy-18))

**¿Cómo demuestra la verificación de integridad que no se perdió ningún registro, petición por petición?**
Cruza el CSV del cliente (`X-Request-Id` y código de cada respuesta) con `request_logs`: cada 200
debe estar `success`, cada 429 `rejected_budget`, y el total de `success` de la ventana debe ser
igual al de respuestas 200. Además: `spent <= budget`, `spent` = Σ costos + reservas abiertas,
payload ⇔ `success`, sin duplicados.

**¿Qué es una reserva colgada, por qué no es dinero perdido y qué la evita?**
Una petición que quedó en `reserved` porque el gateway no pudo confirmar el cierre (503 en el
cierre). Su estimación sigue retenida en `spent`, a la vista: se puede reconciliar. La evita un plazo
de reintentos que cubra la pausa de escrituras (60 s, #49).

**¿Cuánto tarda el dashboard en mostrar un nodo apagado, y por qué pasa primero por «sin respuesta» y después por «caído»?**
«Sin respuesta» al instante: el nodo queda con 0 líderes y `yb_servers_metrics` no lo alcanza.
«Caído» a los 60 s, cuando el master lo da por muerto tras 60 s sin latidos y `yb_servers()` deja de
listarlo. Al encenderlo vuelve a «vivo» en ~4 s.

**¿Por qué las series del dashboard leen solo el índice de fechas y nunca `request_payloads`?**
El índice `request_logs_created_at_idx` incluye las columnas que necesitan (`INCLUDE`): se resuelven
con un `Index Only Scan`, sin leer la tabla ni los textos (fragmentación vertical).

**¿Por qué el dashboard no puede contar los 503 en la base?**
Porque un 503 ocurre justamente cuando la base no responde: antes de la reserva no queda ninguna
fila; en el cierre, la fila queda en `reserved` y el dashboard la muestra como «sin cerrar» pasados
120 s. Solo el cliente (o el CSV de Locust) ve el 503.

### Frente de aplicación (lo explica Luis)

**¿Por qué estimar la entrada en bytes y reenviar siempre el límite de salida garantiza que el cierre no exceda el presupuesto?**
Cada token cubre al menos un byte, así que los bytes son una cota superior de los tokens de entrada;
y la salida nunca pasa del límite porque el gateway siempre se lo envía al proveedor. Con el precio
**máximo** de la cadena del alias, el costo real nunca supera lo reservado: si la reserva cupo, el
cierre cabe. ([Regla de costo](contrato-api.md#regla-de-costo))

**¿Qué pasa si un precio cambia entre la reserva y el cierre de una petición?**
Nada: el gateway lee el precio de cada eslabón **una vez** por petición y usa ese mismo precio para
estimar y para cobrar. Por eso los precios se cambian sin tráfico (para las peticiones nuevas).

**¿Por qué el 429 lleva `x-should-retry: false` y el 503 `true`?**
El SDK de OpenAI reintenta solo los 429 y los 5xx salvo que el servidor diga lo contrario. Un 429 por
presupuesto no se arregla reintentando; un 503 sí puede resolverse cuando el clúster recupera la
mayoría (con `Retry-After: 2`).

**¿Cómo funciona la conmutación entre proveedores y cuánto se cobra?** *(nueva)*
Cada alias es una cadena: `chat-default` = Gemini → Ollama → mock. Un error de red, timeout, HTTP
distinto de 200 o falta de clave pasa al siguiente eslabón con la misma reserva. Se cobra con el
precio de quien respondió y el log guarda `attempts`; si todos fallan, se libera la reserva → 502.
Medido: con la clave de Gemini inválida respondió Ollama (`attempts=2`); con Ollama apagado, el mock.

**¿Por qué el gateway puede tener dos instancias sin coordinarse entre ellas?** *(nueva)*
No guarda estado: presupuestos, consumo y claves viven en la base, y la reserva atómica serializa a
las dos instancias sobre la misma fila. Nginx reparte en round robin; si una instancia no acepta
conexiones, manda la petición a la otra, pero **no** repite un POST que ya envió (podría cobrar dos
veces).

**¿Por qué el plazo de reintentos es de 60 s si la pausa de escrituras suele durar 15 s? ¿Qué pasa con una petición si el plazo se agota en el cierre?**
Hay que cubrir el peor caso, no el típico: una vez la pausa llegó a ~30 s, más 10 s de una sentencia
colgada en el nodo que se apaga. Con 30 s, 4 de 812 peticiones dieron 503 en el cierre y quedaron en
`reserved`. Con 60 s, 0 fallos. Si se agotara: 503, reserva retenida, nunca sobregasto.

**Con dos nodos caídos, ¿por qué `/health` responde 503 en 4 s y una petición tarda ~60 s?**
`/health` hace un `SELECT 1` con `DB_CONNECT_TIMEOUT` (2 s), sin reintentos: dice el estado ahora.
Una petición reintenta cada paso hasta `DB_RETRY_DEADLINE` (60 s) por si la base vuelve; solo
entonces falla cerrado.

**En el dashboard, ¿qué significa un hueco en las barras de tráfico y por qué la latencia sube justo después? ¿Qué son las peticiones «sin cerrar» y por qué no son dinero perdido?**
El hueco es la pausa de escrituras: los usuarios esperan mientras el gateway reintenta, y nada
termina. Las primeras peticiones que cierran después cargan esa espera (latencia de ~15–20 s) y
luego vuelve a la base. «Sin cerrar» son reservas colgadas (ver arriba): retenidas y a la vista.

**¿Por qué una prueba de Locust cortada por tiempo deja más `success` en la base que respuestas 200 en el cliente?**
Si Locust corta a los usuarios con la petición en vuelo, el gateway termina y registra `success`,
pero el cliente nunca recibe el 200. Por eso la carga usa `--stop-timeout`: las peticiones en vuelo
terminan antes de cerrar.

**¿Por qué un equipo procesa menos peticiones por segundo con 20 conexiones que con 2, y qué hace el gateway al respecto?**
Todas las reservas de un equipo actualizan la misma fila. En *read committed*, YugabyteDB despierta a
todas las sentencias que esperaban esa fila; una gana y las demás reinician con una pausa: el ritmo
**baja** con más concurrencia (23–41/s con 2 conexiones, 4–10/s con 20). Medido en la carga: 8
usuarios ≈ 27/s, 20 ≈ 6/s, sin fallos ni sobregasto. El gateway hoy solo reintenta los `40001`.
**Duda abierta:** Luis recomendó en #11 un candado por equipo en cada instancia (una sentencia a la
vez por `team_id`) que no se implementó en #12. ([Revisión](modelo-datos.md#revisión-con-datos-reales-11))

## Registro de ensayos

| # | Fecha | Sam explicó | Luis explicó | Demo en vivo | Dudas que quedaron | Cerradas antes del siguiente |
|---|---|---|---|---|---|---|
| — | 2026-12-08 | simulacro con Claude sobre el frente de datos (ver abajo) | — | — | — | — |
