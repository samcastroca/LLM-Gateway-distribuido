"""Pruebas de fallos de nodos del clúster (issue #18). Un solo comando, desde la raíz del repo:

    uv run --directory scripts prueba_fallos.py

Con el sistema completo levantado (`docker compose up -d --wait`), corre dos casos:

un-nodo    Apaga yb-node-2 mientras unas sondas reservan y cierran sin parar en su propia base
           (prueba_fallos). Mide cuándo HAProxy lo marca DOWN y cuánto tiempo se detienen las
           escrituras. Lo enciende y mide, consultando el clúster, cuándo vuelve: HAProxy UP, el
           master lo lista, sin tablets sub-replicadas y con líderes otra vez. Termina con la
           verificación de integridad (#19) sobre lo que escribieron las sondas.
dos-nodos  Apaga yb-node-2 y yb-node-3: sin mayoría no hay escrituras. Comprueba que el gateway
           responde 503 (en /health y en una petición real, con una clave temporal) y que, al
           restaurar el clúster, spent no cambió y la petición no dejó registro: fail closed.

Pase lo que pase, al terminar enciende los nodos apagados y espera a que el clúster esté sano. Los
tiempos quedan en scripts/results/fallos-<fecha>.json y el resumen en .md, listo para
docs/pruebas.md. Sale con 0 si todo se cumple, 1 si falla alguna comprobación y 2 si no pudo
correr (el clúster no estaba sano al empezar, o falta docker).

Puede correr mientras corre Locust (#20): sus escrituras van a su propia base, y del sistema solo
lee el gasto de un equipo y crea y revoca una clave temporal.
"""

import argparse
import csv
import io
import json
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import psycopg

import generar_api_key
import verificar_integridad
from flujo import AgotoReintentos, Estadisticas, Peticion, Sesion, periodo_actual

RAIZ = Path(__file__).resolve().parents[1]
RESULTADOS = Path(__file__).resolve().parent / "results"
BASE_SONDAS = "prueba_fallos"
NODOS = ("yb-node-1", "yb-node-2", "yb-node-3")
CIERRE = dict(
    provider="mock", model="mock-1", prompt_tokens=5, completion_tokens=50,
    cost=Decimal("0.000505"), attempts=1, latency_ms=5,
    messages=[{"role": "user", "content": "Hola"}], response="simulada",
)  # fmt: skip


# --- Lecturas del estado del clúster (puras o casi: fáciles de probar) -----------------------


def parsear_haproxy(texto_csv: str, backend: str = "yb_nodes") -> dict[str, str]:
    """{servidor: estado} del CSV de estadísticas de HAProxy (UP, DOWN, 'UP 1/2', ...)."""
    filas = csv.DictReader(io.StringIO(texto_csv.lstrip("# ")))
    return {
        f["svname"]: f["status"]
        for f in filas
        if f["pxname"] == backend and f["svname"] not in ("FRONTEND", "BACKEND")
    }


def pausa_de_escrituras(
    completadas: list[float], desde: float, hasta: float
) -> tuple[float, float] | None:
    """La pausa más larga entre escrituras completadas que empieza dentro de [desde, hasta].

    Devuelve (inicio, fin) de esa pausa, o None si no hubo escrituras después de `desde`.
    """
    previas = [t for t in completadas if t <= desde]
    posteriores = sorted(t for t in completadas if t > desde)
    if not posteriores:
        return None
    puntos = ([max(previas)] if previas else [desde]) + posteriores
    pausas = [(a, b) for a, b in zip(puntos, puntos[1:], strict=False) if a <= hasta]
    return max(pausas, key=lambda p: p[1] - p[0]) if pausas else None


@dataclass
class Prueba:
    args: argparse.Namespace
    t0: float = field(default_factory=time.monotonic)
    eventos: list[tuple[float, str]] = field(default_factory=list)
    medidas: dict = field(default_factory=dict)
    fallas: list[str] = field(default_factory=list)
    apagados: set[str] = field(default_factory=set)

    # --- Utilidades ----------------------------------------------------------------------------

    def ahora(self) -> float:
        return time.monotonic() - self.t0

    def evento(self, texto: str) -> float:
        t = self.ahora()
        self.eventos.append((t, texto))
        print(f"  [t={t:6.1f}s] {texto}", flush=True)
        return t

    def comprobar(self, nombre: str, ok: bool, detalle: str = "") -> bool:
        print(f"[{'OK ' if ok else 'FALLA'}] {nombre}" + (f"  ({detalle})" if detalle else ""))
        if not ok:
            self.fallas.append(nombre)
        return ok

    def conectar(self, dbname: str = "yugabyte", plazo: float = 30) -> psycopg.Connection:
        """Conexión vía HAProxy. Reintenta hasta `plazo` segundos: recién encendido, un nodo
        puede pasar los chequeos de HAProxy y todavía cortar la conexión YSQL."""
        a = self.args
        fin = time.monotonic() + plazo
        while True:
            try:
                return psycopg.connect(
                    host=a.host, port=a.port, dbname=dbname, user=a.user, password=a.password,
                    autocommit=True, connect_timeout=3,
                )  # fmt: skip
            except psycopg.OperationalError:
                if time.monotonic() >= fin:
                    raise
                time.sleep(1)

    @staticmethod
    def ysql_listo(nodo: str) -> bool:
        """El nodo responde SELECT 1 por YSQL, consultado dentro de su contenedor."""
        try:
            r = subprocess.run(
                ["docker", "exec", nodo, "bin/ysqlsh", "-h", nodo, "-tAc", "SELECT 1"],
                capture_output=True, text=True, timeout=10,
            )  # fmt: skip
            return r.stdout.strip() == "1"
        except (OSError, subprocess.TimeoutExpired):
            return False

    def docker(self, accion: str, *nodos: str) -> None:
        hilos = [
            threading.Thread(
                target=subprocess.run,
                args=(["docker", accion, n],),
                kwargs={"check": True, "capture_output": True},
            )
            for n in nodos
        ]
        for h in hilos:
            h.start()
        for h in hilos:
            h.join()
        (self.apagados.update if accion == "stop" else self.apagados.difference_update)(nodos)

    def http(self, ruta: str, metodo="GET", cuerpo=None, clave=None, timeout=120):
        """(código, cabeceras, segundos). Código 0 si no hubo respuesta."""
        datos = json.dumps(cuerpo).encode() if cuerpo is not None else None
        pedido = urllib.request.Request(self.args.gateway + ruta, data=datos, method=metodo)
        pedido.add_header("Content-Type", "application/json")
        if clave:
            pedido.add_header("Authorization", f"Bearer {clave}")
        inicio = time.monotonic()
        try:
            with urllib.request.urlopen(pedido, timeout=timeout) as r:
                return r.status, dict(r.headers), time.monotonic() - inicio
        except urllib.error.HTTPError as e:
            return e.code, dict(e.headers), time.monotonic() - inicio
        except OSError:
            return 0, {}, time.monotonic() - inicio

    def haproxy(self) -> dict[str, str] | None:
        try:
            with urllib.request.urlopen(self.args.haproxy_stats + "/;csv", timeout=2) as r:
                return parsear_haproxy(r.read().decode())
        except OSError:
            return None

    def master(self, ruta: str = "/api/v1/health-check") -> dict | None:
        try:
            with urllib.request.urlopen(self.args.master + ruta, timeout=3) as r:
                return json.load(r)
        except (OSError, ValueError):
            return None

    def tservers(self) -> dict[str, tuple[str, int]] | None:
        """{nodo: (ALIVE o DEAD, tablets de usuario que tiene)} según el master."""
        datos = self.master("/api/v1/tablet-servers")
        if datos is None:
            return None
        return {
            host.split(":")[0]: (v["status"], v["user_tablets_total"])
            for por_zona in datos.values()
            for host, v in por_zona.items()
        }

    def cluster(self) -> dict:
        """Lo que se consulta para saber si un nodo volvió y el clúster quedó sincronizado."""
        estado = {
            "haproxy": self.haproxy(),
            "master": self.master(),
            "tservers": self.tservers(),
            "servidores": None,
        }
        with ThreadPoolExecutor(len(NODOS)) as hilos:
            estado["ysql"] = dict(zip(NODOS, hilos.map(self.ysql_listo, NODOS), strict=True))
        try:
            with self.conectar(plazo=0) as c:
                estado["servidores"] = sorted(
                    r[0] for r in c.execute("SELECT host FROM yb_servers()")
                )
                estado["lideres"] = dict(
                    c.execute(
                        "SELECT split_part(leader, ':', 1), count(*) FROM yb_tablet_metadata "
                        "WHERE leader <> '' GROUP BY 1"
                    ).fetchall()
                )
        except psycopg.Error:
            pass
        return estado

    @staticmethod
    def sano(estado: dict, nodos=NODOS, con_lideres: tuple[str, ...] = ()) -> bool:
        m = estado["master"]
        return (
            estado["haproxy"] is not None
            and all(estado["haproxy"].get(n) == "UP" for n in nodos)
            and estado["servidores"] == sorted(nodos)
            and m is not None
            and not m.get("dead_nodes")
            and not m.get("under_replicated_tablets")
            # Con RF3 y tres nodos, cada nodo tiene una réplica de cada tablet: si a uno le faltan,
            # el master todavía las está copiando (justo después de reiniciarse, health-check
            # puede no listar las sub-replicadas porque aún no tiene los reportes de los nodos).
            and estado["tservers"] is not None
            and all(estado["tservers"].get(n, ("DEAD",))[0] == "ALIVE" for n in nodos)
            and len({estado["tservers"][n][1] for n in nodos}) == 1
            and all(estado.get("ysql", {}).get(n) for n in nodos)
            and all(estado.get("lideres", {}).get(n, 0) > 0 for n in con_lideres)
        )

    def esperar(self, condicion, limite: float, cada: float = 0.5, veces: int = 1):
        """Primer instante (segundos de la prueba) desde el que se cumple `veces` lecturas
        seguidas, o None si vence el límite."""
        fin = time.monotonic() + limite
        desde, seguidas = None, 0
        while time.monotonic() < fin:
            if condicion():
                desde = self.ahora() if seguidas == 0 else desde
                seguidas += 1
                if seguidas >= veces:
                    return desde
            else:
                seguidas = 0
            time.sleep(cada)
        return None

    # --- Caso 1: un nodo -----------------------------------------------------------------------

    def preparar_sondas(self):
        with self.conectar() as admin:
            if not admin.execute(
                "SELECT 1 FROM pg_database WHERE datname = %s", (BASE_SONDAS,)
            ).fetchone():
                admin.execute(f"CREATE DATABASE {BASE_SONDAS}")
        with self.conectar(BASE_SONDAS) as c:
            c.execute((RAIZ / "db" / "schema.sql").read_text(encoding="utf-8"))  # idempotente
            return c.execute(
                "INSERT INTO teams (name, monthly_budget) VALUES (%s, 1000) RETURNING team_id",
                (f"fallos-{datetime.now(UTC):%Y%m%d-%H%M%S}",),
            ).fetchone()[0]

    def sonda(self, team_id, parar: threading.Event, completadas: list, stats: Estadisticas):
        sesion = Sesion(lambda: self.conectar(BASE_SONDAS, plazo=0), stats)
        while not parar.is_set():
            p = Peticion(team_id, Decimal("0.001"))
            try:
                if sesion.reservar(p):
                    sesion.cerrar(p, **CIERRE)
                completadas.append(time.monotonic() - self.t0)
            except (AgotoReintentos, psycopg.Error):
                pass  # quedó contado en stats; la sonda sigue
        sesion.descartar()

    def un_nodo(self):
        a = self.args
        print(f"\n=== Un nodo: {a.nodo} apagado {a.caido_s} s, con {a.sondas} sondas escribiendo")
        team_id = self.preparar_sondas()
        parar, completadas, stats = threading.Event(), [], Estadisticas()
        hilos = [
            threading.Thread(target=self.sonda, args=(team_id, parar, completadas, stats))
            for _ in range(a.sondas)
        ]
        for h in hilos:
            h.start()
        time.sleep(5)  # línea base con el clúster sano

        t_stop = self.evento(f"docker stop {a.nodo}")
        self.docker("stop", a.nodo)
        t_parado = self.evento(f"{a.nodo} detenido")
        t_down = self.esperar(lambda: (self.haproxy() or {}).get(a.nodo, "").startswith("DOWN"), 30)
        if t_down is not None:
            self.evento(f"HAProxy marca {a.nodo} DOWN")
        restante = a.caido_s - (self.ahora() - t_stop)
        time.sleep(max(0.0, restante))

        t_start = self.evento(f"docker start {a.nodo}")
        self.docker("start", a.nodo)
        hitos = {}
        for nombre, condicion in (
            ("haproxy_up", lambda: (self.haproxy() or {}).get(a.nodo) == "UP"),
            ("master_lo_lista", lambda: a.nodo in (self.cluster()["servidores"] or [])),
            ("sincronizado", lambda: self.sano(self.cluster(), con_lideres=(a.nodo,))),
        ):
            estable = 3 if nombre == "sincronizado" else 1
            hitos[nombre] = self.esperar(condicion, a.limite_s, cada=1, veces=estable)
            if hitos[nombre] is not None:
                self.evento(nombre.replace("_", " "))
        time.sleep(3)  # unas escrituras más con el nodo de vuelta
        parar.set()
        for h in hilos:
            h.join()

        pausa = pausa_de_escrituras(completadas, t_stop, t_start)
        errores = Counter()
        for (paso, tipo, _), n in stats.errores.items():
            errores[f"{paso} {tipo}"] += n
        antes = sum(1 for t in completadas if t_stop - 5 <= t < t_stop) / 5
        m = {
            "nodo": a.nodo,
            "docker_stop_s": round(t_parado - t_stop, 1),
            "haproxy_down_s": None if t_down is None else round(t_down - t_stop, 1),
            "escrituras_por_s_antes": round(antes, 1),
            "pausa_escrituras_s": None if pausa is None else round(pausa[1] - pausa[0], 1),
            "escrituras_vuelven_s": None if pausa is None else round(pausa[1] - t_stop, 1),
            "caido_s": round(t_start - t_stop, 1),
            **{k: None if v is None else round(v - t_start, 1) for k, v in hitos.items()},
            "escrituras_completadas": len(completadas),
            "errores": dict(errores),
            "abandonadas": sum(stats.abandonadas.values()),
        }
        self.medidas["un_nodo"] = m
        print()
        self.comprobar("HAProxy marca DOWN el nodo apagado", t_down is not None,
                       f"{m['haproxy_down_s']} s después del docker stop")  # fmt: skip
        self.comprobar(
            "las escrituras vuelven con un nodo caído",
            pausa is not None and pausa[1] < t_start,
            f"pausa de {m['pausa_escrituras_s']} s; vuelven a los {m['escrituras_vuelven_s']} s"
            f", con el nodo todavía apagado",
        )
        self.comprobar(
            "el nodo se reincorpora y el clúster queda sincronizado",
            all(v is not None for v in hitos.values()),
            ", ".join(f"{k.replace('_', ' ')}: {m[k]} s" for k in hitos)
            + " después del docker start",
        )
        self.comprobar(
            "ninguna escritura abandonada (503) durante la falla",
            m["abandonadas"] == 0,
            f"{m['escrituras_completadas']} completadas; errores reintentados: {m['errores']}",
        )
        with self.conectar(BASE_SONDAS) as c:
            for r in verificar_integridad.verificar(c, equipos=[team_id]):
                self.comprobar(f"integridad de las sondas: {r.nombre}", r.ok, r.detalle)

    # --- Caso 2: dos nodos ---------------------------------------------------------------------

    def gasto(self, team_id) -> Decimal:
        with self.conectar() as c:
            fila = c.execute(
                "SELECT spent FROM team_usage WHERE team_id = %s AND period = %s",
                (team_id, periodo_actual()),
            ).fetchone()
        return fila[0] if fila else Decimal(0)

    def dos_nodos(self):
        a = self.args
        nodos = (a.nodo, a.segundo)
        print(f"\n=== Dos nodos: {' y '.join(nodos)} apagados, el gateway debe fallar cerrado")
        clave = generar_api_key.nueva_clave()
        with self.conectar() as c:
            fila = c.execute("SELECT team_id FROM teams WHERE name = %s", (a.equipo,)).fetchone()
            if fila is None:
                raise SystemExit(f"error: no existe el equipo {a.equipo} (¿se aplicó db/seed.sql?)")
            team_id = fila[0]
            c.execute(
                "INSERT INTO api_keys (key_hash, team_id, key_prefix) VALUES (%s, %s, %s)",
                (generar_api_key.hash_de(clave), team_id, generar_api_key.prefijo_de(clave)),
            )
        try:
            gasto_antes = self.gasto(team_id)
            cuerpo = {"model": "mock", "messages": [{"role": "user", "content": "Hola"}]}
            sano_antes = self.http(
                "/v1/chat/completions", "POST", {**cuerpo, "max_tokens": 1}, clave
            )
            gasto_antes = self.gasto(team_id)  # ya con esa petición cerrada

            t_stop = self.evento(f"docker stop {' '.join(nodos)}")
            self.docker("stop", *nodos)
            self.evento("detenidos")
            t_sin_nodos = self.esperar(
                lambda: not any(s == "UP" for s in (self.haproxy() or {"x": "UP"}).values()), 30
            )
            if t_sin_nodos is not None:
                self.evento("HAProxy no tiene ningún nodo UP")
            t_health = self.esperar(lambda: self.http("/health", timeout=10)[0] == 503, 30)
            if t_health is not None:
                self.evento("/health responde 503")
            self.evento("POST /v1/chat/completions con el clúster sin mayoría...")
            codigo, cabeceras, duracion = self.http("/v1/chat/completions", "POST", cuerpo, clave)
            rid = cabeceras.get("X-Request-Id") or cabeceras.get("x-request-id")
            self.evento(f"respuesta {codigo} en {duracion:.1f} s")
        finally:
            t_start = self.evento(f"docker start {' '.join(nodos)}")
            self.docker("start", *nodos)
            t_sano = self.esperar(lambda: self.sano(self.cluster()), a.limite_s, cada=1, veces=3)
            if t_sano is not None:
                self.evento("clúster sano")
            try:
                with self.conectar() as c:
                    c.execute(
                        "UPDATE api_keys SET status = 'revoked', revoked_at = now() "
                        "WHERE key_hash = %s",
                        (generar_api_key.hash_de(clave),),
                    )
            except psycopg.Error:
                prefijo = generar_api_key.prefijo_de(clave)
                self.comprobar(
                    "se revocó la clave temporal", False,
                    f"revocar a mano: generar_api_key.py revocar {prefijo}",
                )  # fmt: skip
        gasto_despues = self.gasto(team_id)
        with self.conectar() as c:
            registrada = (
                rid is not None
                and c.execute("SELECT 1 FROM request_logs WHERE request_id = %s", (rid,)).fetchone()
                is not None
            )
        self.medidas["dos_nodos"] = {
            "nodos": list(nodos),
            "peticion_previa": sano_antes[0],
            "haproxy_sin_nodos_s": None if t_sin_nodos is None else round(t_sin_nodos - t_stop, 1),
            "health_503_s": None if t_health is None else round(t_health - t_stop, 1),
            "peticion_codigo": codigo,
            "peticion_s": round(duracion, 1),
            "peticion_x_should_retry": cabeceras.get("x-should-retry"),
            "gasto_antes": str(gasto_antes),
            "gasto_despues": str(gasto_despues),
            "recuperacion_s": None if t_sano is None else round(t_sano - t_start, 1),
        }
        m = self.medidas["dos_nodos"]
        print()
        self.comprobar("el gateway respondía antes de la falla", sano_antes[0] == 200,
                       f"HTTP {sano_antes[0]}")  # fmt: skip
        self.comprobar("/health responde 503 sin mayoría", t_health is not None,
                       f"{m['health_503_s']} s después del docker stop")  # fmt: skip
        self.comprobar(
            "una petición real responde 503 (fail closed)",
            codigo == 503 and m["peticion_x_should_retry"] == "true",
            f"HTTP {codigo} en {m['peticion_s']} s, x-should-retry: {m['peticion_x_should_retry']}",
        )
        self.comprobar("spent no cambió", gasto_antes == gasto_despues,
                       f"{gasto_antes} -> {gasto_despues}")  # fmt: skip
        self.comprobar("la petición rechazada no dejó registro", not registrada,
                       f"request_id {rid}")  # fmt: skip
        self.comprobar("el clúster queda sano al terminar", t_sano is not None,
                       f"{m['recuperacion_s']} s después del docker start")  # fmt: skip

    # --- Resumen -------------------------------------------------------------------------------

    def resumen(self) -> str:
        u, d = self.medidas.get("un_nodo"), self.medidas.get("dos_nodos")
        lineas = [f"Prueba de fallos del {datetime.now(UTC):%Y-%m-%d %H:%M} UTC.", ""]
        if u:
            lineas += [
                f"**Un nodo ({u['nodo']} apagado {u['caido_s']} s, sondas escribiendo):**", "",
                "| Medida | Segundos |", "|---|---|",
                f"| HAProxy lo marca DOWN, desde el `docker stop` | {u['haproxy_down_s']} |",
                f"| Pausa de las escrituras | {u['pausa_escrituras_s']} |",
                f"| Las escrituras vuelven, desde el `docker stop` | {u['escrituras_vuelven_s']} |",
                f"| HAProxy lo marca UP, desde el `docker start` | {u['haproxy_up']} |",
                f"| El master lo lista | {u['master_lo_lista']} |",
                f"| Sincronizado: sin tablets sub-replicadas y con líderes | {u['sincronizado']} |",
                "",
            ]  # fmt: skip
        if d:
            lineas += [
                f"**Dos nodos ({' y '.join(d['nodos'])} apagados):** `/health` respondió 503 a "
                f"los {d['health_503_s']} s y una petición real respondió {d['peticion_codigo']} "
                f"en {d['peticion_s']} s (`x-should-retry: {d['peticion_x_should_retry']}`). "
                f"`spent` no cambió ({d['gasto_antes']}) y la petición no dejó registro. El "
                f"clúster volvió a estar sano {d['recuperacion_s']} s después del `docker start`.",
                "",
            ]
        fallas = "fallaron: " + "; ".join(self.fallas) + "." if self.fallas else ""
        lineas.append("Resultado: " + (fallas or "todo se cumplió."))
        return "\n".join(lineas)

    def guardar(self) -> Path:
        RESULTADOS.mkdir(exist_ok=True)
        base = RESULTADOS / f"fallos-{datetime.now(UTC):%Y%m%d-%H%M%S}"
        datos = {"medidas": self.medidas, "eventos": self.eventos, "fallas": self.fallas}
        base.with_suffix(".json").write_text(json.dumps(datos, indent=2, default=str), "utf-8")
        base.with_suffix(".md").write_text(self.resumen() + "\n", "utf-8")
        return base


def parsear(argv):
    p = argparse.ArgumentParser(prog="prueba_fallos.py", description=__doc__.split("\n")[0])
    p.add_argument("caso", nargs="?", choices=("todo", "un-nodo", "dos-nodos"), default="todo")
    p.add_argument("--nodo", default="yb-node-2", help="el que se apaga (yb-node-2)")
    p.add_argument("--segundo", default="yb-node-3", help="el otro, en dos-nodos (yb-node-3)")
    p.add_argument("--caido-s", type=float, default=40, help="segundos apagado en un-nodo (40)")
    p.add_argument("--sondas", type=int, default=3, help="conexiones escribiendo en un-nodo (3)")
    p.add_argument("--limite-s", type=float, default=300, help="espera máxima para volver (300)")
    p.add_argument("--equipo", default="soporte", help="equipo de la petición real en dos-nodos")
    p.add_argument(
        "--gateway", default=f"http://127.0.0.1:{os.environ.get('GATEWAY_PORT', '8080')}"
    )
    p.add_argument("--haproxy-stats", default="http://127.0.0.1:8404")
    p.add_argument(
        "--master", default="http://127.0.0.1:7000", help="UI de un master que no se apaga"
    )
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=int(os.environ.get("HAPROXY_YSQL_PORT", "15433")))
    p.add_argument("--user", default=os.environ.get("DB_USER", "yugabyte"))
    p.add_argument("--password", default=os.environ.get("DB_PASSWORD", "yugabyte"))
    return p.parse_args(argv)


def main(argv=None) -> int:
    args = parsear(argv)
    prueba = Prueba(args)
    try:
        subprocess.run(["docker", "version"], check=True, capture_output=True)
    except (OSError, subprocess.CalledProcessError):
        print("error: no se encontró docker", file=sys.stderr)
        return 2
    estado = prueba.cluster()
    if not Prueba.sano(estado):
        print(f"error: el clúster no está sano al empezar: {estado}", file=sys.stderr)
        return 2
    try:
        if args.caso in ("todo", "un-nodo"):
            prueba.un_nodo()
        if args.caso in ("todo", "dos-nodos"):
            prueba.dos_nodos()
    finally:
        if prueba.apagados:  # una excepción a mitad: el clúster no queda roto
            print(f"restaurando {', '.join(sorted(prueba.apagados))}...", file=sys.stderr)
            prueba.docker("start", *prueba.apagados)
            prueba.esperar(lambda: Prueba.sano(prueba.cluster()), args.limite_s, cada=1, veces=3)
    ruta = prueba.guardar()
    print("\n" + prueba.resumen())
    print(f"\nTiempos en {ruta.with_suffix('.json')} y resumen en {ruta.with_suffix('.md')}")
    return 0 if not prueba.fallas else 1


if __name__ == "__main__":
    sys.exit(main())
