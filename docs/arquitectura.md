# Arquitectura

> Documento vivo: cualquier PR que cambie un componente o el flujo lo actualiza. Cada afirmación
> sobre la distribución trae la salida real del clúster que la respalda y el comando para repetirla.
> Las tablas y sentencias están en [`modelo-datos.md`](modelo-datos.md); las mediciones de fallos,
> en [`pruebas.md`](pruebas.md).

## Componentes

```mermaid
flowchart LR
    Apps["Aplicaciones cliente<br/>una API key por equipo"] -->|"HTTP :8080"| NG["Nginx<br/>round robin"]
    NG --> G1["gateway-1"]
    NG --> G2["gateway-2"]
    G1 --> P["Proveedores<br/>Ollama, Gemini, mock"]
    G2 --> P
    G1 -->|"YSQL"| HA["HAProxy<br/>leastconn y chequeo pgsql"]
    G2 -->|"YSQL"| HA
    D["Dashboard<br/>Streamlit"] -->|"YSQL"| HA
    HA --> N1[("yb-node-1")]
    HA --> N2[("yb-node-2")]
    HA --> N3[("yb-node-3")]
    N1 -.-|"Raft, RF3"| N2
    N2 -.-|"Raft, RF3"| N3
    N1 -.-|"Raft, RF3"| N3
```

| Componente | Función | Responsable |
|---|---|---|
| Aplicaciones cliente | Simulan los consumidores; cada equipo usa su propia API key. | — |
| Nginx | Reparte las peticiones entre las instancias del gateway. | Sam |
| Gateway (×2) | FastAPI sin estado: autentica, reserva presupuesto, enruta, registra. | Sam |
| HAProxy | Punto único de entrada a la base; saca de rotación al nodo caído. | Luis |
| YugabyteDB (3 nodos, RF3) | Equipos, claves, presupuestos, consumo y registros. | Luis |
| Proveedores | Ollama (local), Gemini (nube, endpoint compatible con OpenAI), mock (carga). | Sam |
| Dashboard | Streamlit: gasto por equipo, peticiones, latencia y estado del clúster. | Sam (consultas: Luis) |

Los gateways no guardan estado: presupuesto, consumo y claves viven solo en la base, así que cualquier
instancia atiende cualquier petición, y las dos reservan sobre la misma fila del equipo.

## Flujo de una petición

Cada flecha hacia la base es un archivo de [`db/queries/`](../db/queries/), que el gateway ejecuta
tal cual. Ante un fallo de la base, cada paso se reintenta completo hasta `DB_RETRY_DEADLINE` (60 s) y después responde
503 (*fail closed*): es seguro porque cada escritura es idempotente por `request_id`
([ADR 0004](adr/0004-reserva-con-registro.md)).

```mermaid
sequenceDiagram
    autonumber
    participant App
    participant NG as Nginx
    participant GW as Gateway
    participant DB as YugabyteDB vía HAProxy
    participant LLM as Proveedor
    App->>NG: POST /v1/chat/completions con Bearer sk-gw-...
    NG->>GW: a gateway-1 o gateway-2
    GW->>DB: authenticate.sql, busca sha256(clave) en api_keys
    DB-->>GW: team_id, o 0 filas y 401
    GW->>DB: model_price.sql, el precio para estimar y para cobrar
    GW->>DB: reserve.sql, UPDATE team_usage SET spent = spent + est WHERE spent + est ≤ budget, e INSERT del log en reserved, en UNA sentencia
    alt 0 filas
        GW->>DB: open_period.sql y reserve.sql otra vez, por si el mes no estaba abierto
        opt sigue en 0 filas
            GW->>DB: reject.sql, log en rejected_budget
            GW-->>App: 429 budget_exceeded
        end
    end
    GW->>LLM: chat, siempre con max_tokens, la cota del costo
    alt el proveedor falla
        GW->>DB: release.sql, log en provider_error y spent menos est, en una sentencia
        GW-->>App: 502 all_providers_failed
    end
    GW->>DB: BEGIN, settle.sql con log en success y spent menos est más costo, settle_payload.sql con los textos, COMMIT
    GW-->>App: 200 en formato OpenAI, con X-Request-Id
```

| Paso | Archivo | Tablas | Efecto en `spent` | Por qué así |
|---|---|---|---|---|
| Autenticación | `authenticate.sql` | `api_keys` | — | solo se guarda el SHA-256 de la clave |
| Precio | `model_price.sql` | `model_prices` | — | el mismo precio estima la reserva y calcula el costo real |
| Reserva | `reserve.sql` | `team_usage`, `request_logs` | `+ estimado` | verificar y descontar en una sentencia condicional: dos instancias nunca aprueban juntas más que el presupuesto. El log queda en `reserved` en la misma sentencia, así un reintento nunca cobra dos veces |
| Abrir el mes | `open_period.sql` | `team_usage` | — | la fila del mes se crea la primera vez que se necesita |
| Rechazo | `reject.sql` | `request_logs` | — | el 429 también queda registrado |
| Cierre | `settle.sql` + `settle_payload.sql`, en una transacción | `request_logs`, `team_usage`, `request_payloads` | `− estimado + real` | el log, el ajuste y los textos se confirman juntos o no se confirma nada |
| Liberación | `release.sql` | `request_logs`, `team_usage` | `− estimado` | si falla el proveedor, la reserva se devuelve y el log queda en `provider_error` |

La estimación es una cota superior: cuenta la entrada en bytes UTF-8, que nunca son menos que
los tokens, y el gateway reenvía siempre el límite de salida. Por eso el costo real nunca supera
lo reservado, y `spent` nunca pasa el presupuesto, ni siquiera por un momento.

## Comportamiento ante fallos

| Falla | Qué pasa | Qué hace el gateway |
|---|---|---|
| Cae 1 nodo | Cada tablet conserva 2 de 3 réplicas (mayoría Raft); los líderes del nodo caído se reeligen en segundos. HAProxy lo marca DOWN en ~3 s y deja de enviarle conexiones. Las transacciones que tocan varios tablets (reserva, cierre) se detienen entre 15 y 18 s, hasta que se mueven los líderes de los tablets de transacciones ([medido en #11](modelo-datos.md#errores-que-el-gateway-reintenta-13)). El dashboard lo muestra `sin respuesta` al instante y `caído` a los 60 s, cuando el master lo da por muerto ([#15](modelo-datos.md#consultas-del-dashboard-15)). | Reintenta cada paso como unidad completa, con espera de 50 ms a 1 s, hasta `DB_RETRY_DEADLINE` (60 s, [elegido con la medición de #49](pruebas.md#plazo-de-reintentos-49)); si se acaba el plazo, 503. Con tráfico, las peticiones en curso tardaron hasta ~19 s (una vez ~32 s) y, con 60 s, ninguna falló. |
| Vuelve el nodo | Conserva sus datos por su volumen y se pone al día: HAProxy lo marca UP en ~4.5 s y queda sincronizado (sin tablets sub-replicadas y con líderes) en ~5 s ([medido en #18](pruebas.md#fallos-de-nodos-18)). Durante ~10 s hay menos peticiones por segundo, mientras los líderes vuelven a repartirse. | Nada. |
| Caen 2 nodos | Se pierde la mayoría: no hay escrituras. El nodo que queda tampoco completa conexiones YSQL, así que HAProxy marca los tres DOWN y cierra al instante las conexiones nuevas. | Fail closed: reintenta hasta el plazo y responde 503 `database_unavailable` al agotar el plazo (59.9 s con `DB_RETRY_DEADLINE=60`; `/health`, 503 en 4 s), sin cobrar ni registrar ([medido en #18 y #49](pruebas.md#plazo-de-reintentos-49)). Al volver los nodos, el clúster queda sano en 11–30 s. |
| Cae una instancia del gateway | Las peticiones que ya estaba atendiendo terminan si la parada es ordenada (`docker stop`). | Nginx no puede conectar con ella y manda las conexiones nuevas a la otra; la deja fuera 5 s y vuelve a probar. Con tráfico concurrente, cero errores (medido en #14). Un POST que ya llegó a una instancia no se repite en la otra, para no cobrar dos veces. |
| Falla un proveedor | Error de red, timeout (`OLLAMA_TIMEOUT_S`, `GEMINI_TIMEOUT_S`), HTTP distinto de 200 o sin clave. | Pasa al siguiente eslabón de la cadena del alias (`chat-default`: Gemini → Ollama → mock) con la misma reserva; cobra con el precio de quien respondió. Si todos fallan: libera la reserva y 502. Medido en #16: con la clave de Gemini inválida respondió Ollama (`attempts=2`); con Ollama apagado también, el mock (`attempts=3`). |

## Distribución de los datos

El proyecto aplica los tres esquemas de distribución del curso (informe §6):

| Esquema | Dónde | Cómo | Evidencia |
|---|---|---|---|
| Fragmentación horizontal | todas las tablas, en especial `request_logs` | cada tabla se divide en tablets por el hash de su PK; los registros, por `request_id` y no por equipo | [abajo](#fragmentación-horizontal) |
| Replicación en espejo | todo el clúster | RF3 con 3 nodos: cada nodo tiene una copia de cada tablet, y cada tablet tiene un líder | [abajo](#replicación-en-espejo) |
| Fragmentación vertical | `request_logs` y `request_payloads` | los metadatos de cada petición, separados de los textos del prompt y la respuesta | [abajo](#fragmentación-vertical) |

La partición por mes de `request_logs`, opcional en el informe, quedó fuera. El porqué está en las
[decisiones del modelo de datos](modelo-datos.md#decisiones).

### Fragmentación horizontal

`request_logs` y `request_payloads` tienen 6 tablets cada una, dos líderes por nodo. Cada fila va al
tablet cuyo rango contiene `yb_hash_code(request_id)`. Como el `request_id` es aleatorio, las
peticiones de un mismo equipo se reparten entre todos los tablets y nodos: un equipo con mucho
tráfico no carga un solo nodo.

```mermaid
flowchart LR
    R["fila nueva<br/>request_id"] -->|"yb_hash_code"| H{"rango de hash<br/>0 a 65535"}
    H -->|"0 a 10921"| T1["tablet 1"]
    H -->|"10922 a 21844"| T2["tablet 2"]
    H -->|"21845 a 32767"| T3["tablet 3"]
    H -->|"32768 a 43689"| T4["tablet 4"]
    H -->|"43690 a 54612"| T5["tablet 5"]
    H -->|"54613 a 65535"| T6["tablet 6"]
    T1 ==>|"líder"| N2["yb-node-2"]
    T2 ==>|"líder"| N1["yb-node-1"]
    T3 ==>|"líder"| N3["yb-node-3"]
    T4 ==>|"líder"| N1
    T5 ==>|"líder"| N2
    T6 ==>|"líder"| N3
```

Evidencia: las 2480 peticiones de una corrida de `prueba_concurrencia.py` (6 equipos, 30 s) cayeron
entre el 15.3 % y el 17.8 % en cada tablet, cuando lo ideal es el 16.7 %:

```text
$ uv run --directory scripts prueba_concurrencia.py --conexiones 6 ciclo --equipos 6 --duracion 30
request_logs por tablet (2480 filas):  406 (16.4 %)  404 (16.3 %)  441 (17.8 %)  379 (15.3 %)  426 (17.2 %)  424 (17.1 %)
```

Líder y réplicas de cada tablet. Es [`db/queries/dashboard/tablets.sql`](../db/queries/dashboard/tablets.sql), filtrado a las dos tablas:

```text
      tabla       | desde | hasta |   lider   |            replicas
------------------+-------+-------+-----------+---------------------------------
 request_logs     |     0 | 10922 | yb-node-2 | yb-node-1, yb-node-2, yb-node-3
 request_logs     | 10922 | 21845 | yb-node-1 | yb-node-1, yb-node-2, yb-node-3
 request_logs     | 21845 | 32768 | yb-node-3 | yb-node-1, yb-node-2, yb-node-3
 request_logs     | 32768 | 43690 | yb-node-1 | yb-node-1, yb-node-2, yb-node-3
 request_logs     | 43690 | 54613 | yb-node-2 | yb-node-1, yb-node-2, yb-node-3
 request_logs     | 54613 | 65536 | yb-node-3 | yb-node-1, yb-node-2, yb-node-3
 request_payloads |     0 | 10922 | yb-node-3 | yb-node-1, yb-node-2, yb-node-3
 request_payloads | 10922 | 21845 | yb-node-3 | yb-node-1, yb-node-2, yb-node-3
 request_payloads | 21845 | 32768 | yb-node-2 | yb-node-1, yb-node-2, yb-node-3
 request_payloads | 32768 | 43690 | yb-node-1 | yb-node-1, yb-node-2, yb-node-3
 request_payloads | 43690 | 54613 | yb-node-2 | yb-node-1, yb-node-2, yb-node-3
 request_payloads | 54613 | 65536 | yb-node-1 | yb-node-1, yb-node-2, yb-node-3

   nodo    | lideres de request_logs
-----------+-------------------------
 yb-node-1 |       2
 yb-node-2 |       2
 yb-node-3 |       2
```

El master reparte los líderes y puede moverlos, así que cada tabla y cada corrida los tienen en
nodos distintos. Lo que se mantiene es el reparto: dos líderes por nodo en las tablas de 6 tablets
y uno en las de 3. Las tablas chicas (`teams`, `api_keys`, `team_usage`, `model_prices`) tienen
3 tablets: uno por nodo.

### Replicación en espejo

Cada tablet es un grupo Raft de 3 réplicas, una por nodo. El líder recibe las escrituras y las
confirma cuando las tiene 2 de las 3 réplicas: con un nodo apagado sigue habiendo mayoría, así que
no se pierde nada ni se dejan de aceptar escrituras.

```mermaid
sequenceDiagram
    participant GW as Gateway
    participant L as líder del tablet en yb-node-2
    participant F1 as réplica en yb-node-1
    participant F3 as réplica en yb-node-3
    GW->>L: escritura, por ejemplo reserve.sql
    par en paralelo
        L->>F1: entrada del log Raft
    and
        L->>F3: entrada del log Raft
    end
    F1-->>L: ok
    Note over L,F1: 2 de 3 réplicas es mayoría: la escritura queda confirmada
    L-->>GW: confirmada
    F3-->>L: ok, llega después y no hace falta esperarla
```

Evidencia: la configuración del clúster pide 3 réplicas, al menos una en cada zona (un nodo por
zona), y el master confirma que los tres nodos tienen las mismas tablets:

```text
$ docker exec yb-node-1 bin/yb-admin -master_addresses yb-node-1:7100,yb-node-2:7100,yb-node-3:7100 get_universe_config
"replicationInfo": {"liveReplicas": {"numReplicas": 3, "placementBlocks": [
    {"cloudInfo": {"placementZone": "zone3"}, "minNumReplicas": 1},
    {"cloudInfo": {"placementZone": "zone1"}, "minNumReplicas": 1},
    {"cloudInfo": {"placementZone": "zone2"}, "minNumReplicas": 1}]}}

$ curl localhost:7000/api/v1/tablet-servers   (resumido)
yb-node-1 ALIVE tablets de usuario 78 líderes 24
yb-node-2 ALIVE tablets de usuario 78 líderes 27
yb-node-3 ALIVE tablets de usuario 78 líderes 27
```

### Fragmentación vertical

Los metadatos de cada petición viven en `request_logs`; los textos, en `request_payloads`, con el
mismo `request_id` como clave y su propia fragmentación por hash. El payload solo existe para las
peticiones `success` y se escribe en la misma transacción del cierre.

```mermaid
erDiagram
    request_logs ||--o| request_payloads : "mismo request_id"
    request_logs {
        uuid request_id PK "HASH, 6 tablets"
        uuid team_id
        date period
        text model_alias
        text status
        text provider
        text model
        int prompt_tokens
        int completion_tokens
        numeric estimated_cost
        numeric cost
        smallint attempts
        int latency_ms
        text error
        timestamptz created_at
    }
    request_payloads {
        uuid request_id PK "HASH, 6 tablets"
        jsonb messages
        text response
    }
```

Qué gana:

- **El dashboard nunca lee los textos.** Sus series de tiempo se resuelven con un *Index Only Scan*
  del índice de fechas de `request_logs`, sin tocar ni esa tabla ni `request_payloads`
  ([medido en #15](modelo-datos.md#consultas-del-dashboard-15)). Un test comprueba que ninguna
  consulta del dashboard nombra `request_payloads`.
- **Los textos se pueden restringir o borrar** antes que los datos de costo, sin tocar la
  contabilidad.
- **Las filas de metadatos se mantienen chicas.** Con el mock, cuyos textos son cortos, una fila
  de `request_logs` mide 136 bytes y una de `request_payloads`, 179. Con un modelo real, la
  respuesta pasa a ser de miles de bytes, mientras los metadatos siguen igual:

```text
      tabla       | filas | bytes_por_fila
------------------+-------+----------------
 request_logs     |  2480 |            136
 request_payloads |  2242 |            179
```

### Al caer y volver un nodo

Con `yb-node-2` apagado, cada tablet conserva 2 de sus 3 réplicas, que siguen siendo mayoría, así
que no se pierde ningún dato. Raft elige un líder nuevo, entre las réplicas que quedan, para cada
tablet que lideraba el nodo caído. Al encenderlo, el nodo se pone al día y el master le devuelve
líderes.

```mermaid
flowchart LR
    subgraph A["1. Antes: dos líderes por nodo"]
        a1["yb-node-1: tablets 2 y 5"]
        a2["yb-node-2: tablets 1 y 3"]
        a3["yb-node-3: tablets 4 y 6"]
    end
    subgraph B["2. yb-node-2 apagado"]
        b1["yb-node-1: tablets 1, 2 y 5"]
        b2["yb-node-2: apagado"]
        b3["yb-node-3: tablets 3, 4 y 6"]
    end
    subgraph C["3. yb-node-2 encendido"]
        c1["yb-node-1: tablets 2 y 5"]
        c2["yb-node-2: tablets 1 y 3"]
        c3["yb-node-3: tablets 4 y 6"]
    end
    A -->|"docker stop: Raft elige líderes nuevos en segundos"| B
    B -->|"docker start: se pone al día y recupera sus líderes"| C
```

Evidencia: el líder de cada tablet de `request_logs`, del 1 al 6, leído con
[`tablets.sql`](../db/queries/dashboard/tablets.sql) mientras se apagaba y encendía el nodo (#15):

```text
líderes de request_logs antes:              ['yb-node-2', 'yb-node-1', 'yb-node-2', 'yb-node-3', 'yb-node-1', 'yb-node-3']
líderes de request_logs con el nodo apagado: ['yb-node-1', 'yb-node-1', 'yb-node-3', 'yb-node-3', 'yb-node-1', 'yb-node-3']
líderes de request_logs después:            ['yb-node-2', 'yb-node-1', 'yb-node-2', 'yb-node-3', 'yb-node-1', 'yb-node-3']
```

Los tiempos los mide [`scripts/prueba_fallos.py`](../scripts/README.md#fallos-de-nodos-prueba_fallospy-18) (#18):

| Medida | Segundos |
|---|---|
| HAProxy marca DOWN el nodo apagado | 3.5 |
| Pausa de las escrituras: hasta que se mueven los líderes de los tablets de transacciones | 15 a 18 |
| HAProxy lo marca UP de nuevo, desde el `docker start` | 4.5 |
| Sincronizado: sin tablets sub-replicadas, las mismas tablets en los tres nodos, con líderes | 5 a 6 |

Si al nodo le faltan réplicas cuando vuelve, el master se las copia enteras (*remote bootstrap*).
Lo vimos después de apagar dos nodos: 2 tablets tardaron unos 3 minutos. Por eso la prueba de
fallos no da el clúster por sincronizado solo porque el master lo diga: exige que los tres nodos
tengan las mismas tablets.

Con dos nodos apagados ya no hay mayoría: no hay escrituras, y el gateway responde 503 sin cobrar
ni registrar ([medido en #18](pruebas.md#fallos-de-nodos-18)).

### Latencia antes, durante y después de la falla

Medido con la prueba de carga de #20 ([`escenario.py`](pruebas.md#carga-con-un-nodo-apagado-20)):
8 usuarios contra el equipo `marketing` por Nginx, proveedor simulado de 200 ms, `yb-node-2`
apagado en t=41.1 s y encendido en t=80.6 s. Son las 3180 respuestas de la corrida, todas 200,
agrupadas por el segundo en que **terminaron**:

```mermaid
xychart-beta
    title "Respuestas por segundo, cada 5 s (yb-node-2 apagado de t=41 a t=81)"
    x-axis "segundo de la prueba" ["0", "5", "10", "15", "20", "25", "30", "35", "40", "45", "50", "55", "60", "65", "70", "75", "80", "85", "90", "95", "100", "105", "110", "115"]
    y-axis "respuestas por segundo" 0 --> 40
    bar [19.0, 33.6, 33.6, 31.6, 32.8, 31.6, 34.6, 20.4, 0, 0, 10.4, 34.2, 34.8, 34.6, 31.6, 29.6, 11.6, 28.8, 33.8, 32.2, 30.8, 28.0, 34.0, 24.4]
```

| Tramo | Segundos | Respuestas | Por segundo | p50 | p95 | Máx. |
|---|---|---|---|---|---|---|
| 1 · antes del apagado | 0–41.1 | 1186 | 28.9 | 232 ms | 303 ms | 2.5 s |
| 2 · pausa de las escrituras | 41.1–55.0 | 52 | 3.7 | 227 ms | 15.7 s | 15.7 s |
| 3 · nodo apagado, ya recuperado | 55.0–80.6 | 838 | 32.7 | 228 ms | 285 ms | 0.9 s |
| 4 · nodo encendido de nuevo | 80.6–119.6 | 1104 | 28.3 | 242 ms | 439 ms | 2.8 s |

Cómo se lee:

1. **Antes**, ~30 respuestas por segundo con un p95 de 0.3 s. El primer tramo de 5 s es más bajo
   porque Locust todavía está arrancando.
2. **Al apagar el nodo**, no termina ninguna petición durante 14.5 s. Las escrituras esperan a que
   Raft elija líderes nuevos para los tablets que lideraba `yb-node-2`, en especial los de estado de
   transacciones. El gateway reintenta en lugar de fallar, así que las peticiones en vuelo **esperan**
   y terminan bien: de ahí el máximo de 15.7 s. El tramo dura los 13.9 s del tiempo de recuperación
   de #20, igual que la pausa que midió #18 (15–18 s).
3. **Con el nodo todavía apagado**, el sistema vuelve al ritmo y la latencia de antes. Con 2 de 3
   réplicas, cada tablet sigue teniendo mayoría: no hace falta el tercer nodo para escribir.
4. **Al encender el nodo**, hay una baja breve (t=80–85: 11.6 por segundo, p95 de 2.3 s) mientras
   el nodo se pone al día y el master le devuelve líderes; después, de nuevo como antes.

En todo el recorrido: **0 fallos** y verificación de integridad TODO OK (3180 éxitos en la base =
3180 respuestas 200). Otra corrida idéntica (`validacion-60s-2`, apagado en t=40.7 s) da lo mismo:

| Tramo | Respuestas | Por segundo | p50 | p95 |
|---|---|---|---|---|
| 1 · antes | 1101 | 27.1 | 234 ms | 382 ms |
| 2 · pausa | 38 | 2.7 | 233 ms | 15.6 s |
| 3 · nodo apagado, recuperado | 769 | 30.2 | 229 ms | 308 ms |
| 4 · nodo encendido | 1104 | 28.3 | 233 ms | 403 ms |

> Los tramos 2 y 3 los separa el tiempo de recuperación que calcula `escenario.py`. Cada respuesta
> se ubica por su fin (inicio + latencia, de `respuestas.csv`), contado desde el inicio de la primera
> petición. `escenario.py` mide sus eventos desde un instante tomado justo antes de lanzar Locust:
> la diferencia es de menos de 1 s.
