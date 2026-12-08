# Pruebas de carga y de fallos

> Resultados de la Etapa 5 (#18, #19, #20). Los crudos van en `loadtest/results/` y
> `scripts/results/` (no versionados); aquí va el resumen reproducible.

## Escenario (informe §9)

1. Equipo con presupuesto de US$1; cientos de peticiones concurrentes al proveedor mock,
   repartidas entre las dos instancias.
2. A mitad de la prueba: `docker stop yb-node-2`.
3. El tráfico continúa tras unos segundos de reintentos.
4. `docker start yb-node-2`: el nodo se reincorpora.
5. Una petición real con Ollama de punta a punta.

## Criterios de éxito

| Criterio | Verificación | Resultado |
|---|---|---|
| Disponibilidad | el gateway responde con un nodo apagado | **Cumple.** Carga (#20): 0 fallos en 6284 y 3180 peticiones, 789 y 828 respuestas exitosas con `yb-node-2` apagado |
| Sin sobregasto | gasto final ≤ presupuesto | **Cumple.** Equipo de US$1: el presupuesto frenó en t=91.7 s (4324 respuestas 429) y el gasto quedó en US$0.995355 |
| Sin pérdida de datos | registros = respuestas exitosas | **Cumple.** 1960 `success` = 1960 respuestas 200 y 3180 = 3180, sin reservas colgadas (`verificar_integridad.py --respuestas`) |
| Recuperación | el nodo vuelve y queda sincronizado | **Cumple.** Sano 8–12 s después del `docker start`; sincronizado (sin tablets sub-replicadas) en 5.1–5.9 s (#18) |
| Métricas | latencia antes/durante/después y tiempo de recuperación | p50 ≈ 230–240 ms antes y después; el tráfico vuelve a la línea base 13.9–17.9 s después del apagado (detalle abajo) |

## Carga con un nodo apagado (#20)

[`loadtest/escenario.py`](../loadtest/README.md) corre el escenario completo en un comando: crea una
clave del equipo, lanza Locust por Nginx contra el proveedor simulado, apaga `yb-node-2` en t=40 s
y lo enciende en t=80 s, mide, corre la verificación de integridad con el CSV de respuestas y revoca
la clave. 8 usuarios concurrentes, 120 s, el 2026-12-08:

| Corrida | Peticiones | Fallos | Por instancia | p50 / p95 antes | p50 / p95 después | Recuperación | Sin respuestas | Nodo sano tras el start | Integridad |
|---|---|---|---|---|---|---|---|---|---|
| `herramientas-internas` (US$1) | 6284: 1960 × 200, 4324 × 429 | 0 | 3142 / 3142 | 243 / 586 ms | 230 / 390 ms | 17.9 s | 11.0 s | 12.0 s | TODO OK, 1960 = 1960 |
| `marketing` (US$20) | 3180 × 200 | 0 | 1590 / 1590 | 233 / 309 ms | 234 / 370 ms | 13.9 s | 14.5 s | 8.2 s | TODO OK, 3180 = 3180 |

- **Recuperación**: desde el `docker stop` hasta el primer segundo a partir del cual hay respuestas
  exitosas en 5 segundos seguidos con p95 ≤ 1.5 × el p95 base. Coincide con la pausa de las
  escrituras que midió #18 (15–18 s).
- Las fases se asignan por el **inicio** de cada petición: las que estaban en vuelo al apagar el
  nodo cuentan en «antes» (por eso su máximo es de ~15 s) y, como los 8 usuarios esperaban esas,
  casi ninguna petición empezó durante la pausa.
- En el equipo de US$1 el presupuesto frenó en t=91.7 s: desde ahí el gateway rechazó con 429 sin
  llamar al proveedor, y el gasto quedó en US$0.995355 (la siguiente reserva, de US$0.005144, ya no
  cabía).

### Concurrencia sobre un mismo equipo

Línea base sin fallas (`--sin-fallo`, 20 s), todo el tráfico de **un** equipo:

| Usuarios | Peticiones | Por segundo | p50 | p95 |
|---|---|---|---|---|
| 8 | 534 | ~27 | 242 ms | 353 ms |
| 20 | 117 | ~6 | 1.9 s | 10.1 s |
| 40 | 166 | ~8 | 5.1 s | 8.6 s |

Toda reserva de un equipo actualiza la misma fila de `team_usage`: es la serialización que impide
el sobregasto. Con 20 o más peticiones a la vez del mismo equipo, YugabyteDB agota sus reintentos
internos (`40001`, medido en #11) y el gateway reintenta con espera, así que el rendimiento de ese
equipo **cae** en lugar de estabilizarse. Siempre sin fallos y sin sobregasto. Por eso el escenario
usa 8 usuarios. Equipos distintos no compiten entre sí: cada uno tiene su fila.

## Verificación de integridad (#19)

[`scripts/verificar_integridad.py`](../scripts/README.md#integridad-verificar_integridadpy-19)
comprueba las reglas de [`modelo-datos.md`](modelo-datos.md#lo-que-comprueba-la-verificación-de-integridad-19).
Con el CSV de respuestas de Locust, además cruza cada respuesta con su registro.

Corridas hasta ahora, siempre con `yb-node-2` apagado a mitad:

| Prueba | Resultado |
|---|---|
| `prueba_concurrencia.py ciclo`: 6 equipos, 60 s, nodo apagado de t=15 a t=40 | **TODO OK**: 3026 `success` = 3026 respuestas 200, y `spent` cuadra exacto |
| gateway (#12) y Locust con 20 usuarios en 75 s, nodo apagado de t=20 a t=45, **sin** `--stop-timeout` | 440 `success` y 422 respuestas 200. Las 18 de diferencia se crearon en los últimos 3 s: Locust cortó a los usuarios con la petición en vuelo |
| la misma prueba, con `--stop-timeout 60` | **682 = 682**; gasto, presupuesto y payloads cuadran. Falla «sin reservas colgadas»: 6 peticiones respondieron 503 en el cierre durante la caída y quedaron en `reserved`, porque el gateway todavía no reintenta (#13) |
| la misma prueba, con `--stop-timeout 60` y los reintentos de #13 | **TODO OK**: 997 peticiones sin un solo error, 997 `success` = 997 respuestas 200 y ninguna reserva colgada. La más lenta tardó 17.7 s, mientras el gateway reintentaba durante la conmutación |

## Plazo de reintentos (#49)

`DB_RETRY_DEADLINE` es cuánto reintenta el gateway cada paso contra la base antes de responder 503
(*fail closed*). Debe cubrir la pausa de escrituras al apagar un nodo; si no, una petición cuyo
cierre cae en la pausa responde 503 y queda en `reserved` (reserva retenida, a la vista, nunca
sobregasto).

**Medición con 30 s** (`escenario.py --equipo marketing`, 8 usuarios, `yb-node-2` apagado de t=40 a
t=80, 2026-12-08):

| Corrida | 503 | Pausa sin respuestas | Petición exitosa más lenta | Recuperación | Integridad |
|---|---|---|---|---|---|
| 1 | 0 | 12.2 s | 16.5 s | 22.1 s | TODO OK, 3047 = 3047 |
| 2 | 0 | 15.0 s | 18.8 s | 14.6 s | TODO OK, 2700 = 2700 |
| 3 | 0 | 11.1 s | 16.5 s | 14.0 s | TODO OK, 3155 = 3155 |
| 4 | 0 | 14.7 s | 15.8 s | 14.2 s | TODO OK, 3107 = 3107 |
| 5 | 0 | 14.9 s | 15.8 s | 14.2 s | TODO OK, 3216 = 3216 |

Con las de antes: #18 midió en la base pausas de 15.3 y 17.6 s; #20, 11.0 y 14.5 s. Y en la
verificación de #17 una pausa llegó a **~30 s**: la exitosa más lenta tardó 31.8 s y 4 de 812
peticiones dieron 503 en el cierre (quedaron en `reserved` en `soporte`).

**Decisión: 60 s.** Una petición alcanzada por la pausa espera la pausa (típica 11–18 s, peor caso
medido ~30 s), más lo que tarda en fallar una sentencia colgada en el nodo que se apaga
(`DB_STATEMENT_TIMEOUT_MS`, 10 s), más la espera entre reintentos (hasta 1 s). 60 s cubre el peor
caso con margen. Lo que no cambia: sin mayoría, el gateway sigue respondiendo 503, ahora a los 60 s.
Los timeouts de afuera lo acompañan: el peor caso de una petición es reserva (60 s) + Gemini (30 s) +
Ollama (60 s) + cierre (60 s) = 210 s, así que `proxy_read_timeout` de Nginx pasa a 240 s y Locust
espera 240 s.

**Validación con 60 s:**

| Prueba | Resultado |
|---|---|
| carga, corrida 1 | 3341 × 200, **0 fallos**, recuperación 14.2 s, integridad TODO OK sin reservas colgadas |
| carga, corrida 2 | 3012 × 200, **0 fallos**, recuperación 14.3 s, integridad TODO OK sin reservas colgadas |
| `prueba_fallos.py dos-nodos` | `/health` 503 a los 4.0 s; una petición real **503 a los 59.9 s** (`x-should-retry: true`); `spent` no cambió y la petición no dejó registro; clúster sano 11.2 s después del `docker start` |

Las corridas se hicieron una tras otra con el mismo equipo. Para que la verificación de integridad no
sume los éxitos de la corrida anterior (su margen por defecto es de 60 s), `escenario.py` le pasa
ahora la ventana exacta de cada corrida.

### Un 502 de Nginx (pendiente)

En la primera grabación del video (#22, con el clúster recién creado), 1 de 1175 peticiones recibió
un **502 de Nginx**: `recv() failed (104: Connection reset by peer) while reading response header
from upstream` desde `gateway-1`, en el segundo del apagado de `yb-node-2`. El gateway no registró
ninguna excepción ni se reinició, y la verificación de integridad dio TODO OK (la petición no tiene
`X-Request-Id`, así que no se puede cruzar). No se repitió en las otras 13 corridas.

## Fallos de nodos (#18)

[`scripts/prueba_fallos.py`](../scripts/README.md#fallos-de-nodos-prueba_fallospy-18), con el
sistema completo (dos gateways detrás de Nginx), el 2026-12-08:

**Un nodo:** `yb-node-2` apagado 40 s, con 3 sondas reservando y cerrando sin parar.

| Medida | Segundos |
|---|---|
| HAProxy lo marca DOWN, desde el `docker stop` | 3.5 |
| Pausa de las escrituras, mientras se mueven los líderes de los tablets de transacciones | 17.6 |
| Las escrituras vuelven, desde el `docker stop`, con el nodo todavía apagado | 17.7 |
| HAProxy lo marca UP, desde el `docker start` | 4.5 |
| El master lo lista | 4.8 |
| Sincronizado: sin tablets sub-replicadas, las mismas tablets en los tres nodos, con líderes | 5.1 |

Ninguna escritura se abandonó: 1477 completadas, con 71 errores que los reintentos resolvieron.
La verificación de integridad sobre las sondas dio TODO OK. En otra corrida, la pausa fue de
15.3 s y la sincronización tardó 5.9 s.

**Dos nodos:** `yb-node-2` y `yb-node-3` apagados. Sin mayoría:
- `/health` respondió 503 a los 4.1 s;
- una petición real respondió 503 a los 29.5 s (el plazo de reintentos de entonces; con 60 s, a los
  59.9 s: ver [#49](#plazo-de-reintentos-49)), con
  `x-should-retry: true`;
- al restaurar, `spent` no había cambiado y la petición no dejó registro: **fail closed**.

El clúster volvió a estar sano 30.3 s después del `docker start`.

## Caché de respuestas (#24)

Opcional y apagada por defecto ([ADR 0005](adr/0005-cache-de-respuestas.md)). Medido con el sistema
completo y `CACHE_TTL_S=300`, en la misma máquina de las demás pruebas.

**Dos peticiones idénticas seguidas** (cliente en el host, por Nginx a `127.0.0.1:8080`):

| Alias | 1.ª (`X-Gateway-Cache: miss`) | 2.ª (`hit`) | En la base, la 2.ª |
|---|---|---|---|
| `ollama` (`llama3.2:1b`) | 934 ms, `gateway-1` | **108 ms**, `gateway-2` | `success`, `provider = 'cache'`, costo 0, `attempts = 0`, con payload |
| `mock` (200 ms simulados) | 278 ms | 171 ms | igual |

La segunda petición no llamó al proveedor, devolvió el mismo texto y `usage`, y la atendió **la otra
instancia**: la caché vive en la base y la comparten. `verificar_integridad.py` después: TODO OK.

**Bajo carga** (`escenario.py --sin-fallo --duracion 45 --equipo marketing`, 8 usuarios, el mismo
mensaje siempre):

| Caché | Peticiones (200) | p50 / p95 | Aciertos | Fallos | Integridad |
|---|---|---|---|---|---|
| apagada | 792 | 280 / 964 ms | — | 0 | TODO OK |
| encendida | 654 | 346 / 1699 ms | todas salvo las primeras de cada usuario | 0 | TODO OK |

Con un solo equipo, la caché **no sube el ritmo**. Un acierto igual reserva y cierra sobre la fila del
equipo, que es el punto de serialización (#11), y además suma la lectura de la caché. Lo que ahorra es
la llamada al proveedor y su costo. Las escrituras simultáneas de la misma clave (`ON CONFLICT DO
UPDATE`) no dieron errores.

> En Windows, un cliente que se conecta a `localhost` puede tardar hasta 2 s extra por petición:
> intenta primero IPv6. Para medir latencias desde el host, usar `127.0.0.1`.

## Cómo reproducir

Carga con un nodo apagado (#20), con el sistema levantado, desde `loadtest/`:

```bash
uv run escenario.py                          # equipo de US$1, 8 usuarios, 120 s, yb-node-2 de t=40 a t=80
uv run escenario.py --equipo marketing       # otro equipo
uv run escenario.py --sin-fallo              # solo la línea base
```

Resultados en `loadtest/results/<fecha>/` (`resumen.md`, `resumen.json`, `respuestas.csv` y las
estadísticas de Locust). El equipo de US$1 queda sin saldo tras una corrida; para repetirla desde
cero, ver `db/README.md` («La demo agota el presupuesto»).

Fallos de nodos, con el sistema levantado:

```bash
uv run --directory scripts prueba_fallos.py
```

`escenario.py` ya corre la verificación de integridad al terminar. Para repetirla sobre una corrida:

```bash
uv run --directory scripts verificar_integridad.py --respuestas ../loadtest/results/<fecha>/respuestas.csv
```
