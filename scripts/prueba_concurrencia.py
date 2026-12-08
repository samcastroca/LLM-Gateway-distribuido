"""Prueba de concurrencia de la reserva atómica, el cierre y la liberación (issue #11).

Corre contra una base propia (por defecto `prueba_concurrencia`), así no toca los datos del sistema.
La crea con db/schema.sql la primera vez y después la reutiliza: cada corrida usa equipos nuevos y
solo mira sus filas. Borrar y crear una base genera decenas de tablets en el clúster, así que
recrearla en cada corrida (--recrear) agrega trabajo de fondo que altera las mediciones. Desde la
raíz del repo, con el clúster arriba:

    uv run --directory scripts prueba_concurrencia.py reservas
    uv run --directory scripts prueba_concurrencia.py ciclo --duracion 30
    uv run --directory scripts prueba_concurrencia.py ciclo --duracion 60 \\
        --apagar yb-node-2 --apagar-a 15 --encender-a 35

reservas  N conexiones a la vez contra UN equipo con presupuesto chico. Comprueba que spent nunca
          supera el presupuesto (también mientras corre) y que aprobadas x costo = spent.
ciclo     el flujo completo durante un tiempo: reserva, latencia simulada del proveedor y cierre o
          liberación. Comprueba las igualdades de #19 y que cada resultado confirmado al cliente
          esté en la base. Cuenta los errores que devolvió la base, por paso y SQLSTATE.

Sale con 0 si todas las comprobaciones pasan y con 1 si alguna falla.
"""

import argparse
import os
import random
import subprocess
import sys
import threading
import time
from collections import Counter
from decimal import ROUND_DOWN, Decimal
from pathlib import Path
from uuid import UUID, uuid4

import psycopg

from flujo import AgotoReintentos, Estadisticas, Peticion, Sesion

RAIZ = Path(__file__).resolve().parents[1]
DOCE = Decimal("0.000000000001")
TABLETS_LOGS = 6  # SPLIT INTO 6 TABLETS en request_logs (db/schema.sql)


class Prueba:
    def __init__(self, args):
        self.args = args
        self.fallas = 0

    # --- Conexiones y base -----------------------------------------------------------------------

    def conectar(self, dbname=None) -> psycopg.Connection:
        return psycopg.connect(
            host=self.args.host,
            port=self.args.port,
            dbname=dbname or self.args.base,
            user=os.environ.get("DB_USER", "yugabyte"),
            password=os.environ.get("DB_PASSWORD", "yugabyte"),
            autocommit=True,
            connect_timeout=5,
            options="-c statement_timeout=10000",
        )

    def preparar_base(self):
        with self.conectar("yugabyte") as admin:
            if self.args.recrear:
                admin.execute(f"DROP DATABASE IF EXISTS {self.args.base}")
            existe = admin.execute(
                "SELECT 1 FROM pg_database WHERE datname = %s", (self.args.base,)
            ).fetchone()
            if not existe:
                admin.execute(f"CREATE DATABASE {self.args.base}")
        with self.conectar() as conn:  # el esquema es idempotente
            conn.execute((RAIZ / "db" / "schema.sql").read_text(encoding="utf-8"))

    def crear_equipos(self, cantidad: int, presupuesto: Decimal) -> list[UUID]:
        # Sin abrir el período: la primera reserva de cada hilo lo abre (paso 2b), así la prueba
        # también ejercita la apertura concurrente.
        corrida = uuid4().hex[:8]
        with self.conectar() as conn:
            return [
                conn.execute(
                    "INSERT INTO teams (name, monthly_budget) VALUES (%s, %s) RETURNING team_id",
                    (f"prueba-{corrida}-{i + 1}", presupuesto),
                ).fetchone()[0]
                for i in range(cantidad)
            ]

    def comprobar(self, nombre: str, ok: bool, detalle: str = ""):
        self.fallas += not ok
        print(f"[{'OK ' if ok else 'FALLA'}] {nombre}" + (f"  ({detalle})" if detalle else ""))

    # --- Hilos -----------------------------------------------------------------------------------

    def monitor(self, equipos: list[UUID], parar: threading.Event, salida: dict):
        """Lee spent y budget sin parar: spent no puede superar el presupuesto en ningún momento."""
        stats = Estadisticas()
        sesion = Sesion(self.conectar, stats)
        muestras = violaciones = errores = 0
        maximo = Decimal(0)
        while not parar.is_set():
            try:
                filas = sesion.conn.execute(
                    "SELECT spent, budget FROM team_usage WHERE team_id = ANY(%s)", (equipos,)
                ).fetchall()
                muestras += 1
                for spent, budget in filas:
                    maximo = max(maximo, spent / budget if budget else Decimal(0))
                    violaciones += spent > budget
            except psycopg.Error:
                errores += 1
                sesion.descartar()
                time.sleep(0.2)
            time.sleep(0.01)
        sesion.descartar()
        salida.update(muestras=muestras, violaciones=violaciones, maximo=maximo, errores=errores)

    def abrir_sesion(self, stats: Estadisticas, barrera: threading.Barrier) -> Sesion | None:
        """Conecta (con reintentos) y espera en la barrera. Si no logra conectar, igual pasa por
        la barrera, para no dejar esperando al resto, y devuelve None."""
        sesion = Sesion(self.conectar, stats)
        try:
            sesion.con_reintentos("conexion", lambda: sesion.conn.execute("SELECT 1"))
        except (AgotoReintentos, psycopg.Error):
            sesion = None
        barrera.wait()
        return sesion

    def correr_hilos(self, objetivo, n: int):
        barrera = threading.Barrier(n + 1)
        hilos = [threading.Thread(target=objetivo, args=(i, barrera)) for i in range(n)]
        for h in hilos:
            h.start()
        barrera.wait()  # todos los hilos conectados: arrancan a la vez
        inicio = time.monotonic()
        for h in hilos:
            h.join()
        return time.monotonic() - inicio

    # --- Escenario: reservas ---------------------------------------------------------------------

    def reservas(self):
        a = self.args
        presupuesto, costo = Decimal(a.presupuesto), Decimal(a.costo)
        self.preparar_base()
        (equipo,) = self.crear_equipos(1, presupuesto)
        stats = Estadisticas()
        resultados: list[tuple[Decimal, bool]] = []
        cerrojo = threading.Lock()

        def trabajador(i, barrera):
            sesion = self.abrir_sesion(stats, barrera)
            if sesion is None:
                return
            propios = []
            rng = random.Random(i)
            for _ in range(a.por_conexion):
                c = costo
                if a.costo_variable:  # entre 0.1 y 2 veces el costo, con 12 decimales
                    c = (costo * Decimal(rng.uniform(0.1, 2))).quantize(DOCE, ROUND_DOWN)
                propios.append((c, sesion.reservar(Peticion(equipo, c))))
            sesion.descartar()
            with cerrojo:
                resultados.extend(propios)

        parar, vigilado = threading.Event(), {}
        vigia = threading.Thread(target=self.monitor, args=([equipo], parar, vigilado))
        vigia.start()
        duracion = self.correr_hilos(trabajador, a.conexiones)
        parar.set()
        vigia.join()

        aprobadas = [c for c, ok in resultados if ok]
        with self.conectar() as conn:
            spent, budget = conn.execute(
                "SELECT spent, budget FROM team_usage WHERE team_id = %s", (equipo,)
            ).fetchone()
            por_estado = dict(
                conn.execute(
                    "SELECT status, count(*) FROM request_logs WHERE team_id = %s GROUP BY 1",
                    (equipo,),
                ).fetchall()
            )
            reservado = conn.execute(
                "SELECT coalesce(sum(estimated_cost), 0) FROM request_logs "
                "WHERE team_id = %s AND status = 'reserved'",
                (equipo,),
            ).fetchone()[0]

        intentos = a.conexiones * a.por_conexion
        print(
            f"\n{a.conexiones} conexiones x {a.por_conexion} reservas = {intentos} intentos "
            f"en {duracion:.2f} s ({intentos / duracion:.0f}/s) contra un equipo con "
            f"presupuesto {budget} y costo {'variable' if a.costo_variable else costo}"
        )
        print(
            f"aprobadas: {len(aprobadas)}   rechazadas: {intentos - len(aprobadas)}   "
            f"spent final: {spent}"
        )
        print(
            f"monitor: {vigilado['muestras']} lecturas de spent durante la prueba, máximo "
            f"{vigilado['maximo'] * 100:.4f} % del presupuesto"
        )
        print()
        self.comprobar("spent <= budget al final", spent <= budget, f"{spent} <= {budget}")
        self.comprobar(
            "spent <= budget en todas las lecturas durante la prueba",
            vigilado["violaciones"] == 0 and vigilado["muestras"] > 0,
            f"{vigilado['violaciones']} violaciones en {vigilado['muestras']} lecturas",
        )
        self.comprobar(
            "suma de los costos aprobados = spent",
            sum(aprobadas, Decimal(0)) == spent,
            f"{sum(aprobadas, Decimal(0))} = {spent}",
        )
        if not a.costo_variable:
            esperadas = min(intentos, int(presupuesto / costo))
            self.comprobar(
                "aprobadas x costo = spent",
                len(aprobadas) * costo == spent,
                f"{len(aprobadas)} x {costo} = {len(aprobadas) * costo}",
            )
            self.comprobar(
                "se aprueban todas las que caben, ni una más",
                len(aprobadas) == esperadas,
                f"{len(aprobadas)} = {esperadas} = presupuesto / costo",
            )
        self.comprobar(
            "un log 'reserved' por aprobada y uno 'rejected_budget' por rechazada",
            por_estado.get("reserved", 0) == len(aprobadas)
            and por_estado.get("rejected_budget", 0) == intentos - len(aprobadas),
            str(por_estado),
        )
        self.comprobar("spent = suma de estimated_cost de los 'reserved'", reservado == spent)
        self.errores(stats)

    # --- Escenario: ciclo ------------------------------------------------------------------------

    def ciclo(self):
        a = self.args
        self.preparar_base()
        equipos = self.crear_equipos(a.equipos, Decimal(a.presupuesto))
        stats = Estadisticas()
        resultados: list[tuple[UUID, str, float]] = []  # request_id, resultado, segundo
        cerrojo = threading.Lock()
        fin = [0.0]

        def trabajador(i, barrera):
            sesion = self.abrir_sesion(stats, barrera)
            if sesion is None:
                return
            rng = random.Random(i)
            equipo = equipos[i % len(equipos)]
            propios = []
            t0 = time.monotonic()
            fin[0] = t0 + a.duracion
            while time.monotonic() < fin[0]:
                estimado = Decimal(rng.randint(100_000_000, 1_000_000_000)) * DOCE
                p = Peticion(equipo, estimado)
                try:
                    if not sesion.reservar(p):
                        resultado = "rechazada"
                    else:
                        time.sleep(rng.uniform(0, a.latencia_ms / 1000))  # el proveedor
                        if rng.random() < a.fallos:
                            sesion.liberar(p, attempts=3, latency_ms=50, error="simulado")
                            resultado = "liberada"
                        else:
                            costo = (estimado * Decimal(rng.uniform(0.1, 1))).quantize(
                                DOCE, ROUND_DOWN
                            )
                            sesion.cerrar(
                                p,
                                provider="mock",
                                model="mock-1",
                                prompt_tokens=10,
                                completion_tokens=50,
                                cost=costo,
                                attempts=1,
                                latency_ms=20,
                                messages=[{"role": "user", "content": "Hola"}],
                                response="simulada " * 10,
                            )
                            resultado = "exitosa"
                except AgotoReintentos:
                    resultado = "503"
                except psycopg.Error:
                    resultado = "500"  # error no reintentable: ya quedó contado en stats
                propios.append((p.request_id, resultado, time.monotonic() - t0))
            sesion.descartar()
            with cerrojo:
                resultados.extend(propios)

        parar, vigilado = threading.Event(), {}
        vigia = threading.Thread(target=self.monitor, args=(equipos, parar, vigilado))
        vigia.start()
        if a.apagar:
            threading.Thread(target=self.falla_de_nodo, daemon=True).start()
        duracion = self.correr_hilos(trabajador, a.conexiones)
        parar.set()
        vigia.join()

        cliente = Counter(r for _, r, _ in resultados)
        print(
            f"\n{a.conexiones} conexiones durante {duracion:.1f} s contra {a.equipos} equipo(s): "
            f"{len(resultados)} peticiones ({len(resultados) / duracion:.0f}/s)"
        )
        print("resultados vistos por el cliente:", dict(cliente))
        self.linea_de_tiempo(resultados, duracion)
        self.verificar_ciclo(equipos, resultados, vigilado)
        self.distribucion(equipos)
        self.errores(stats)

    def falla_de_nodo(self):
        a = self.args
        time.sleep(a.apagar_a)
        print(f"  [t={a.apagar_a}s] docker stop {a.apagar}", flush=True)
        subprocess.run(["docker", "stop", a.apagar], check=True, capture_output=True)
        if a.encender_a:
            time.sleep(a.encender_a - a.apagar_a)
            print(f"  [t={a.encender_a}s] docker start {a.apagar}", flush=True)
            subprocess.run(["docker", "start", a.apagar], check=True, capture_output=True)

    def linea_de_tiempo(self, resultados, duracion):
        por_segundo = Counter(int(t) for _, r, t in resultados if r not in ("503", "500"))
        print("peticiones completadas por segundo:")
        segundos = range(int(duracion) + 1)
        for inicio in range(0, len(segundos), 15):
            tramo = segundos[inicio : inicio + 15]
            print(f"  t={tramo[0]:>3}s  " + " ".join(f"{por_segundo[s]:>4}" for s in tramo))

    def verificar_ciclo(self, equipos, resultados, vigilado):
        with self.conectar() as conn:
            estados = dict(
                conn.execute(
                    "SELECT request_id, status FROM request_logs WHERE team_id = ANY(%s)",
                    (equipos,),
                ).fetchall()
            )
            cuentas = conn.execute(
                """
                SELECT u.team_id, u.spent, u.budget,
                       coalesce(sum(l.cost) FILTER (WHERE l.status = 'success'), 0),
                       coalesce(sum(l.estimated_cost) FILTER (WHERE l.status = 'reserved'), 0),
                       count(*) FILTER (WHERE l.status = 'success' AND l.cost > l.estimated_cost)
                FROM   team_usage u
                LEFT   JOIN request_logs l ON l.team_id = u.team_id AND l.period = u.period
                WHERE  u.team_id = ANY(%s)
                GROUP  BY u.team_id, u.spent, u.budget
                """,
                (equipos,),
            ).fetchall()
            payloads = conn.execute(
                """
                SELECT count(*) FILTER (WHERE p.request_id IS NULL AND l.status = 'success'),
                       count(*) FILTER (WHERE p.request_id IS NOT NULL AND l.status <> 'success')
                FROM   request_logs l
                LEFT   JOIN request_payloads p USING (request_id)
                WHERE  l.team_id = ANY(%s)
                """,
                (equipos,),
            ).fetchone()
            huerfanos = conn.execute(
                "SELECT count(*) FROM request_payloads p "
                "WHERE NOT EXISTS (SELECT 1 FROM request_logs l WHERE l.request_id = p.request_id)"
            ).fetchone()[0]

        esperado = {
            "exitosa": "success",
            "liberada": "provider_error",
            "rechazada": "rejected_budget",
        }
        perdidas = Counter(
            r for rid, r, _ in resultados if r in esperado and estados.get(rid) != esperado[r]
        )
        abandonadas = Counter(
            estados.get(rid, "sin registro") for rid, r, _ in resultados if r in ("503", "500")
        )
        print()
        self.comprobar(
            "cada resultado confirmado al cliente está en la base con su estado",
            not perdidas,
            f"{sum(perdidas.values())} distintos: {dict(perdidas)}"
            if perdidas
            else f"{sum(r in esperado for _, r, _ in resultados)} peticiones",
        )
        if abandonadas:
            print(f"       sin respuesta (503 o 500), estado en la base: {dict(abandonadas)}")
        for team_id, spent, budget, costos, reservado, excedidos in cuentas:
            equipo = str(team_id)[:8]
            self.comprobar(
                f"[{equipo}] spent = Σ cost(success) + Σ estimated_cost(reserved)",
                spent == costos + reservado,
                f"{spent} = {costos} + {reservado}",
            )
            self.comprobar(f"[{equipo}] spent <= budget", spent <= budget, f"{spent} <= {budget}")
            self.comprobar(f"[{equipo}] cost <= estimated_cost en cada success", excedidos == 0)
        self.comprobar(
            "spent <= budget en todas las lecturas durante la prueba",
            vigilado["violaciones"] == 0,
            f"{vigilado['muestras']} lecturas, máximo {vigilado['maximo'] * 100:.2f} %"
            + (f", {vigilado['errores']} lecturas fallidas" if vigilado["errores"] else ""),
        )
        self.comprobar(
            "existe payload <=> status = 'success'",
            payloads == (0, 0) and huerfanos == 0,
            f"success sin payload: {payloads[0]}, payload sin success: {payloads[1]}, "
            f"payload sin log: {huerfanos}",
        )

    def distribucion(self, equipos: list[UUID]):
        """Filas de request_logs de esta corrida por tablet (rango de yb_hash_code)."""
        # El tablet k empieza en floor(k * 65536 / n): el índice es floor((n(h+1) - 1) / 65536).
        n = TABLETS_LOGS
        with self.conectar() as conn:
            filas = conn.execute(
                f"SELECT ({n} * (yb_hash_code(request_id) + 1) - 1) / 65536, count(*) "
                "FROM request_logs WHERE team_id = ANY(%s) GROUP BY 1 ORDER BY 1",
                (equipos,),
            ).fetchall()
        total = sum(n for _, n in filas)
        print(
            f"\nrequest_logs por tablet ({total} filas):  "
            + "  ".join(f"{n} ({n * 100 / total:.1f} %)" for _, n in filas)
        )

    def errores(self, stats: Estadisticas):
        print("\nerrores devueltos por la base (paso, tipo, SQLSTATE y mensaje):")
        if not stats.errores:
            print("  ninguno")
        for (paso, tipo, descripcion), n in sorted(stats.errores.items(), key=lambda x: -x[1]):
            print(f"  {n:>5}  {paso:10} {tipo:11} {descripcion}")
        if stats.reintentos:
            print(f"reintentos por paso: {dict(stats.reintentos)}")
        if stats.ambiguos_resueltos:
            print(
                f"errores ambiguos resueltos consultando la petición: "
                f"{dict(stats.ambiguos_resueltos)}"
            )
        if stats.abandonadas:
            print(f"reintentos agotados (el gateway respondería 503): {dict(stats.abandonadas)}")


def parsear(argv):
    p = argparse.ArgumentParser(
        prog="prueba_concurrencia.py",
        description=__doc__.split("\n\n")[0],
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=int(os.environ.get("HAPROXY_YSQL_PORT", "15433")))
    p.add_argument("--base", default="prueba_concurrencia", help="se crea si no existe")
    p.add_argument("--recrear", action="store_true", help="borrar la base y crearla de nuevo")
    p.add_argument("--conexiones", type=int, default=60, help="conexiones simultáneas (60)")
    sub = p.add_subparsers(dest="escenario", required=True)
    r = sub.add_parser("reservas", help="carrera de reservas contra un equipo")
    r.add_argument("--por-conexion", type=int, default=5, help="reservas por conexión (5)")
    r.add_argument("--presupuesto", default="0.05", help="USD (0.05)")
    r.add_argument("--costo", default="0.001", help="USD por reserva (0.001)")
    r.add_argument("--costo-variable", action="store_true", help="costos distintos, 12 decimales")
    c = sub.add_parser("ciclo", help="flujo completo durante un tiempo")
    c.add_argument("--duracion", type=float, default=30, help="segundos (30)")
    c.add_argument("--equipos", type=int, default=1, help="equipos entre los que se reparten (1)")
    c.add_argument("--presupuesto", default="1000", help="USD por equipo (1000)")
    c.add_argument("--latencia-ms", type=float, default=20, help="latencia máxima simulada (20)")
    c.add_argument("--fallos", type=float, default=0.1, help="fracción liberada, 502 (0.1)")
    c.add_argument("--apagar", help="contenedor a detener durante la prueba, p. ej. yb-node-2")
    c.add_argument("--apagar-a", type=float, default=15, help="segundo en que se detiene (15)")
    c.add_argument("--encender-a", type=float, help="segundo en que se vuelve a encender")
    return p.parse_args(argv)


def main(argv=None) -> int:
    args = parsear(sys.argv[1:] if argv is None else argv)
    prueba = Prueba(args)
    getattr(prueba, args.escenario)()
    print(f"\n{'TODO OK' if not prueba.fallas else f'{prueba.fallas} FALLAS'}")
    return 1 if prueba.fallas else 0


if __name__ == "__main__":
    sys.exit(main())
