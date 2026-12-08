# infra/yugabyte

Responsable: @LuisCastillo04. Clúster YugabyteDB de 3 nodos con factor de replicación 3 (issue #3)
y nodo único de desarrollo (ADR 0002). Los servicios están en
[`docker-compose.yml`](../../docker-compose.yml); el arranque de cada nodo, en
[`start-node.sh`](start-node.sh).

## Cómo está armado

| | |
|---|---|
| Imagen | `yugabytedb/yugabyte:2025.2.9.1-b3` (línea 2025.2, soporte largo). Fijada en `docker-compose.yml`. |
| Nodos | `yb-node-1`, `yb-node-2`, `yb-node-3`: nombre de contenedor y de host fijos. Cada uno corre un master y un tablet server. |
| Datos | Un volumen nombrado por nodo (`llm-gateway_yb-node-N-data`), montado en `/home/yugabyte/yb_data`. |
| SQL del repo | `./db` montada de solo lectura en `/home/yugabyte/db`: `ysqlsh -f db/schema.sql` desde cualquier nodo ([`db/README.md`](../../db/README.md)). |
| Red | La red interna de Compose, `llm-gateway_default`. Los nodos se anuncian por nombre de host, así que el clúster sobrevive a que Docker les cambie la IP. |
| Zonas | Cada nodo está en su propia zona (`docker.local.zone1..3`). Al unirse el tercer nodo, `yugabyted` fija RF = 3 con una réplica por zona: **cada nodo guarda una copia completa** y el clúster tolera perder uno. |
| Salud | Un nodo está *healthy* si responde `SELECT 1` por YSQL. Eso exige quórum de masters, así que con dos nodos caídos el tercero queda *unhealthy*, como corresponde. |
| Memoria | 1 GiB para el tablet server y 512 MiB para el master de cada nodo, fijados con `memory_limit_hard_bytes` (ver abajo). |

### Arranque

`yb-node-1` funda el clúster; `yb-node-2` se une a él, y `yb-node-3` también, pero espera a que
`yb-node-2` esté listo para que los nodos entren de a uno. Esa espera ocurre **solo en el primer
arranque** (volumen vacío). En un reinicio, cada nodo arranca directo y retoma su lugar con los
datos de su volumen. Si esperara a la semilla, un `docker compose down && up` se bloquearía,
porque la semilla sola no tiene quórum de masters.

### Memoria

El tablet server no respeta el límite de memoria del contenedor: con `--memory=1536m` igual
calcula su límite como el 48 % de la RAM del host (3.68 GB en una máquina de 8 GB). Con tres nodos
en el mismo equipo, cada uno cree tener ese margen. Por eso el límite se fija en `start-node.sh` y
no con `mem_limit` de Docker, que terminaría matando el proceso (OOM) en vez de contenerlo. En
reposo, cada nodo usa entre 300 y 400 MB.

## Puertos

| Servicio | En el host | Uso |
|---|---|---|
| `yb-node-1` | `127.0.0.1:7000` | UI del master |
| `yb-node-2` | `127.0.0.1:7001` | UI del master |
| `yb-node-3` | `127.0.0.1:7002` | UI del master |
| `yb-dev` (perfil `dev`) | `127.0.0.1:${YB_DEV_PORT}` (5434) | YSQL |

Dentro de la red: YSQL `5433`, RPC del master `7100`, RPC del tablet server `9100`, UI del tablet
server `9000`. El YSQL de los nodos no se publica en el host: la entrada única es HAProxy, en `localhost:15433`
([`infra/haproxy`](../haproxy/README.md)).

## Comandos

```bash
docker compose up -d --wait        # levanta el clúster y espera a que los 3 nodos estén healthy
docker compose ps                  # estado de cada nodo
docker exec -it yb-node-1 bin/ysqlsh -h yb-node-1      # consola SQL en un nodo
```

Estado del clúster con `yb-admin` (sirve desde cualquier nodo vivo):

```bash
M=yb-node-1:7100,yb-node-2:7100,yb-node-3:7100
docker exec yb-node-1 bin/yb-admin -master_addresses $M list_all_masters         # masters y líder
docker exec yb-node-1 bin/yb-admin -master_addresses $M list_all_tablet_servers  # ALIVE / DEAD
docker exec yb-node-1 bin/yb-admin -master_addresses $M get_universe_config      # numReplicas = 3
docker exec yb-node-1 bin/yb-admin -master_addresses $M list_tablets ysql.yugabyte <tabla> 0 include_followers
```

El último muestra cada tablet de una tabla con su rango de hash, el nodo líder y los seguidores.
Es la evidencia de la distribución (#7).

Desde SQL, `yb_servers()` lista solo los nodos vivos:

```sql
SELECT host, zone FROM yb_servers() ORDER BY host;
```

En la UI del master (<http://localhost:7000>): *Tablet Servers* (estado de cada nodo), *Tables*
(tablets, líderes y réplicas de cada tabla) y `/cluster-config` (RF y zonas). Las tablets
subreplicadas, por ejemplo mientras un nodo se pone al día, aparecen en:

```bash
docker exec yb-node-1 curl -s yb-node-1:7000/api/v1/tablet-under-replication
```

Apagar y encender un nodo, como en la demo:

```bash
docker stop yb-node-2
docker start yb-node-2
```

Nodo de desarrollo (ADR 0002): un solo nodo, RF = 1, YSQL en `localhost:5434`:

```bash
docker compose --profile dev up -d --wait yb-dev
docker compose --profile dev rm -sf yb-dev        # detenerlo y quitar el contenedor (conserva el volumen)
```

Borrar **todos** los datos y empezar de cero (elimina los volúmenes):

```bash
docker compose down -v
```

## Tiempos medidos

Medidos en esta máquina con la prueba del issue #3. La medición formal, con carga, es la del #18.

| Evento | Tiempo |
|---|---|
| Primer arranque hasta 3 nodos *healthy* | 17 s |
| `docker stop yb-node-2` → una escritura vuelve a ser aceptada | ~1 s |
| `docker stop yb-node-2` → el master lo marca `DEAD` | ~69 s (`tserver_unresponsive_timeout_ms` = 60 s) |
| `docker start yb-node-2` → *healthy* | 4 s |
| `docker start yb-node-2` → sin tablets subreplicadas | 12–36 s |
| `docker compose down && up` → 3 nodos *healthy* | 9 s |
