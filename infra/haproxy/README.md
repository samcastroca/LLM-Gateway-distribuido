# infra/haproxy

Responsable: @LuisCastillo04. Punto único de entrada a YSQL (issue #4). El gateway y el dashboard
se conectan solo a `haproxy:5433`, y HAProxy reparte las conexiones entre los nodos vivos. La
configuración está en [`haproxy.cfg`](haproxy.cfg) y el servicio `haproxy` en
[`docker-compose.yml`](../../docker-compose.yml).

## Cómo funciona

| | |
|---|---|
| Imagen | `haproxy:3.4.9-alpine` (línea 3.4, soporte largo). |
| Modo | TCP en el puerto 5433: HAProxy no interpreta SQL, solo reenvía cada conexión a un nodo. |
| Reparto | `leastconn`: cada conexión nueva va al nodo con menos conexiones abiertas; con empate, rota. Encaja con conexiones largas de pool, mejor que `roundrobin`. |
| Chequeo | `option pgsql-check`: abre una conexión, envía el *StartupMessage* de PostgreSQL y exige que el nodo responda la autenticación. Un nodo apagado, o uno que perdió el quórum y ya no completa conexiones YSQL, falla el chequeo. |
| Nombres | HAProxy resuelve `yb-node-N` en caliente con el DNS de Docker, así que un nodo que reinicia con otra IP vuelve sin reiniciar HAProxy. Arranca aunque falte un nodo (`init-addr none`). |
| Al caer un nodo | `on-marked-down shutdown-sessions`: corta las sesiones abiertas contra ese nodo, para que el pool del gateway reconecte a los vivos en vez de esperar el timeout de una conexión muerta. |
| Al volver un nodo | `init-state fully-down`: un nodo que sale de mantenimiento, o que existe cuando HAProxy arranca, recibe conexiones solo después de pasar los chequeos. |

## Tiempo de detección

Parámetros (`default-server` en `haproxy.cfg`):

| Parámetro | Valor | Qué es |
|---|---|---|
| `inter` | 1 s | intervalo entre chequeos de un nodo sano |
| `fastinter` | 500 ms | intervalo después del primer chequeo fallido |
| `fall` | 2 | chequeos fallidos seguidos para marcar DOWN |
| `rise` | 2 | chequeos exitosos seguidos para marcar UP |
| tiempo máximo de un chequeo | 1 s | `timeout check`; la conexión usa `min(timeout connect, inter)` = 1 s |

**DOWN**: como mucho, `inter + fall × 1 s + (fall − 1) × fastinter` = 1 + 2 + 0.5 = **3.5 s**. Un
contenedor detenido no responde (el chequeo agota su segundo), así que se acerca al máximo:
**3.2 s medidos**. Si el puerto rechaza la conexión al instante (el proceso cayó pero el host
sigue), baja a 0.5–1.5 s.

**UP**: cuando el nodo vuelve a aceptar YSQL, `rise × inter` ≈ 1–2 s más. Medido desde
`docker start yb-node-2`, incluido el arranque del nodo: **3.3 s**.

## Puertos

| En el host | Dentro de la red | Uso |
|---|---|---|
| `127.0.0.1:${HAPROXY_YSQL_PORT}` (15433) | `haproxy:5433` | YSQL balanceado |
| `127.0.0.1:${HAPROXY_STATS_PORT}` (8404) | `haproxy:8404` | página de estadísticas |

El puerto YSQL en el host es 15433 y no 5433 porque 5432 y 5433 suelen estar ocupados por un
PostgreSQL instalado en la máquina. Dentro de Compose el gateway usa `haproxy:5433`.

## Comandos

```bash
docker compose up -d --wait
# Página de estadísticas (se refresca cada 2 s): http://localhost:8404
curl -s "http://localhost:8404/;csv" | cut -d, -f1,2,18,37 | grep yb_nodes   # nodo, estado, chequeo
```

Qué nodo atendió una conexión (desde el host, con cualquier cliente de PostgreSQL):

```sql
-- host 127.0.0.1, puerto 15433, base yugabyte, usuario yugabyte
SELECT current_setting('listen_addresses') AS nodo;
```

Si cambias `haproxy.cfg`, Compose no lo detecta (es un archivo montado):

```bash
docker exec haproxy haproxy -c -f /usr/local/etc/haproxy/haproxy.cfg   # validar
docker compose restart haproxy                                         # aplicar
```

En Git Bash, anteponer `MSYS_NO_PATHCONV=1` a los `docker exec` con rutas absolutas.

## Comportamiento medido

| Escenario | Qué hace HAProxy |
|---|---|
| 3 nodos vivos | 9 conexiones sucesivas: 3 a cada nodo. |
| `docker stop yb-node-2` | DOWN a los 3.2 s (`L4TOUT`). Las conexiones nuevas van solo a `yb-node-1` y `yb-node-3`. Una conexión que estaba abierta en `yb-node-2` falló a los 0.1 s, porque el nodo cerró sus sesiones al apagarse. |
| `docker start yb-node-2` | UP a los 3.3 s (`L7OK`), sin intervención; el reparto vuelve a 3/3/3. |
| Dos nodos caídos | Los tres quedan DOWN: el sobreviviente falla el chequeo por timeout (`L7TOUT`), porque sin quórum no completa conexiones YSQL. Una conexión nueva se cierra al instante (*server closed the connection unexpectedly*) y el gateway responde 503 sin quedarse colgado. Al volver los nodos, los tres quedan UP en 5.4 s. |
