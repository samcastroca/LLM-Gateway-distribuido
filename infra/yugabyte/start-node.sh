#!/usr/bin/env bash
# Arranca un nodo de YugabyteDB con yugabyted. Lo invoca docker-compose.yml:
#
#   start-node.sh <zona> [nodo-semilla] [esperar-a]
#
#   zona          zona del nodo; queda como cloud_location docker.local.<zona>
#   nodo-semilla  nodo al que se une (--join). Sin él, el nodo funda el clúster.
#   esperar-a     en el primer arranque, nodo que debe aceptar YSQL antes de unirse
#                 (por defecto, la semilla). Así los nodos se unen de a uno.
#
# Solo el primer arranque (volumen vacío) espera. En un reinicio, el nodo arranca
# directo: si esperara a la semilla, un `docker compose down && up` quedaría
# bloqueado, porque la semilla sola no tiene quórum de masters.
#
# Memoria: el tablet server ignora el límite de memoria del contenedor (cgroup) y calcula el suyo
# como el 48 % de la RAM del host; con 3 nodos en una misma máquina, cada uno cree tener ~3.7 GB.
# Por eso el límite se fija aquí con memory_limit_hard_bytes y no con mem_limit de Docker (que
# terminaría en un OOM kill en lugar de que YugabyteDB se contenga).
set -euo pipefail

BASE_DIR=/home/yugabyte/yb_data
TSERVER_MEMORIA=$((1024 * 1024 * 1024)) # 1 GiB
MASTER_MEMORIA=$((512 * 1024 * 1024))   # 512 MiB
ZONA="$1"
SEMILLA="${2:-}"
ESPERAR_A="${3:-$SEMILLA}"

args=(
  start
  --base_dir="$BASE_DIR"
  --advertise_address="$(hostname)"
  --cloud_location="docker.local.$ZONA"
  --tserver_flags="memory_limit_hard_bytes=$TSERVER_MEMORIA"
  --master_flags="memory_limit_hard_bytes=$MASTER_MEMORIA"
  --background=false
  --ui=false
)

if [[ -n "$SEMILLA" ]]; then
  if [[ ! -f "$BASE_DIR/conf/yugabyted.conf" ]]; then
    echo "Primer arranque: esperando a que $ESPERAR_A acepte YSQL para unirse a $SEMILLA..."
    until bin/ysqlsh -h "$ESPERAR_A" -c 'SELECT 1' >/dev/null 2>&1; do
      sleep 2
    done
  fi
  args+=(--join="$SEMILLA")
fi

exec bin/yugabyted "${args[@]}"
