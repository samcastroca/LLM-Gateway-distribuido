"""EXPLAIN (ANALYZE, DIST) de cada sentencia de db/queries/ (#11) y del dashboard (#15).

Ejecuta cada sentencia con datos de ejemplo dentro de UNA transacción que al final se deshace
(ROLLBACK), así no cambia nada. Comprueba que ninguna recorra una tabla completa (Seq Scan) y
muestra las peticiones a DocDB que hace cada una. Desde la raíz del repo:

    uv run --directory scripts explicar_sentencias.py [--base prueba_concurrencia]

Dos casos:
  --base prueba_concurrencia   con los miles de filas que deja prueba_concurrencia.py
  --nueva                      base nueva con el esquema, el seed y ANALYZE: tablas diminutas con
                               estadísticas, el caso en que el planificador prefiere recorrer la
                               tabla entera. Es el de la demo, con 3 equipos. Sin los hints de
                               pg_hint_plan, aquí aparece el Seq Scan.

Con --dashboard, en lugar de los pasos del flujo, explica las series de tiempo de
db/queries/dashboard/ (de todos los equipos y de uno) y comprueba que se resuelvan solo con el
índice request_logs_created_at_idx (Index Only Scan). Son lecturas: no cambian nada.
"""

import argparse
import os
import sys
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import psycopg
from psycopg.types.json import Jsonb

from flujo import SQL, periodo_actual

RAIZ = Path(__file__).resolve().parents[1]
DASHBOARD = RAIZ / "db" / "queries" / "dashboard"
SERIES = ("peticiones", "latencia", "errores")
INDICE = "request_logs_created_at_idx"


def explicar(conn, nombre: str, params: dict) -> list[str]:
    filas = conn.execute(
        "EXPLAIN (ANALYZE, DIST, COSTS OFF, TIMING OFF, SUMMARY OFF) " + SQL[nombre], params
    ).fetchall()
    return [f[0] for f in filas]


def explicar_dashboard(conn) -> int:
    """Planes de las series de tiempo del dashboard; 1 si alguna no usa solo el índice."""
    ultimo = conn.execute(
        f"/*+ IndexOnlyScan(request_logs {INDICE}) */ "
        "SELECT team_id FROM request_logs ORDER BY created_at DESC LIMIT 1"
    ).fetchone()
    params = {"minutos": 60, "paso_s": 60, "no_cerrada_s": 120}
    fallas = []
    for nombre in SERIES:
        sql = (DASHBOARD / f"{nombre}.sql").read_text(encoding="utf-8")
        for team_id in (None, ultimo[0] if ultimo else uuid4()):
            plan = [
                f[0]
                for f in conn.execute(
                    "EXPLAIN (ANALYZE, DIST, COSTS OFF, TIMING OFF) " + sql,
                    {**params, "team_id": team_id},
                ).fetchall()
            ]
            alcance = "un equipo" if team_id else "todos los equipos"
            print(f"\n===== dashboard/{nombre}.sql ({alcance})")
            for linea in plan:
                print(f"  {linea}")
            solo_indice = any(f"Index Only Scan using {INDICE}" in linea for linea in plan)
            if not solo_indice or any("Seq Scan" in linea for linea in plan):
                fallas.append(f"{nombre} ({alcance})")
    conn.rollback()
    conn.close()

    print()
    if fallas:
        print(f"[FALLA] no se resuelven solo con {INDICE}: {', '.join(fallas)}")
        return 1
    print(f"[OK ] las {len(SERIES)} series, de todos los equipos y de uno, leen solo {INDICE}")
    print("       (Index Only Scan: ni la tabla request_logs ni request_payloads)")
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="explicar_sentencias.py", description=__doc__.split("\n")[0])
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=int(os.environ.get("HAPROXY_YSQL_PORT", "15433")))
    p.add_argument("--base", default="prueba_concurrencia")
    p.add_argument("--nueva", action="store_true", help="base prueba_explain: esquema+seed+ANALYZE")
    p.add_argument("--dashboard", action="store_true", help="series de tiempo del dashboard (#15)")
    args = p.parse_args(argv)

    def conectar(dbname, autocommit=False):
        return psycopg.connect(
            host=args.host, port=args.port, dbname=dbname, autocommit=autocommit,
            user=os.environ.get("DB_USER", "yugabyte"),
            password=os.environ.get("DB_PASSWORD", "yugabyte"),
        )  # fmt: skip

    if args.nueva:
        args.base = "prueba_explain"
        with conectar("yugabyte", autocommit=True) as admin:
            admin.execute(f"DROP DATABASE IF EXISTS {args.base}")
            admin.execute(f"CREATE DATABASE {args.base}")
        with conectar(args.base, autocommit=True) as nueva:
            for archivo in ("schema.sql", "seed.sql"):
                nueva.execute((RAIZ / "db" / archivo).read_text(encoding="utf-8"))
            nueva.execute("ANALYZE")
    conn = conectar(args.base)
    filas = {
        t: conn.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
        for t in ("teams", "team_usage", "request_logs", "request_payloads", "api_keys")
    }
    print("filas en la base:", ", ".join(f"{t} {n}" for t, n in filas.items()))
    if args.dashboard:
        return explicar_dashboard(conn)

    team_id = conn.execute(
        "INSERT INTO teams (name, monthly_budget) VALUES (%s, 10) RETURNING team_id",
        (f"explain-{uuid4().hex[:8]}",),
    ).fetchone()[0]
    base = {"team_id": team_id, "period": periodo_actual(), "model_alias": "mock"}
    cerrada, liberada, rechazada = (dict(base, request_id=uuid4()) for _ in range(3))
    for r in (cerrada, liberada, rechazada):
        r["estimated_cost"] = Decimal("0.001")
    cierre = {
        "provider": "mock", "model": "mock-1", "prompt_tokens": 5, "completion_tokens": 50,
        "cost": Decimal("0.000505"), "attempts": 1, "latency_ms": 210,
        "messages": Jsonb([{"role": "user", "content": "Hola"}]), "response": "simulada",
    }  # fmt: skip

    pasos = [
        ("authenticate", {"key_hash": "0" * 64}),
        ("model_price", {"provider": "mock", "model": "mock-1"}),
        ("open_period", base),  # crea el período del equipo nuevo
        ("reserve", cerrada),
        ("reserve", liberada),
        ("reject", dict(rechazada, latency_ms=3)),
        ("settle", dict(cerrada, **cierre)),
        ("settle_payload", dict(cerrada, **cierre)),
        ("release", dict(liberada, attempts=3, latency_ms=900, error="simulado")),
        ("find_request", {"request_id": cerrada["request_id"]}),
        (
            "cache_store",
            {
                "cache_key": "a" * 64,
                "model_alias": "mock",
                "provider": "mock",
                "model": "mock-1",
                "response": "simulada",
                "finish_reason": "stop",
                "prompt_tokens": 5,
                "completion_tokens": 50,
                "ttl_s": 300,
            },
        ),
        ("cache_lookup", {"cache_key": "a" * 64}),
    ]
    con_seq_scan = []
    for nombre, params in pasos:
        plan = explicar(conn, nombre, params)
        print(f"\n===== {nombre}.sql")
        for linea in plan:
            print(f"  {linea}")
        if any("Seq Scan" in linea for linea in plan):
            con_seq_scan.append(nombre)
    conn.rollback()
    conn.close()

    print()
    if con_seq_scan:
        print(f"[FALLA] recorren una tabla completa: {', '.join(con_seq_scan)}")
        return 1
    print(f"[OK ] ninguna de las {len(pasos)} sentencias recorre una tabla completa (Seq Scan)")
    print("(todo corrió dentro de una transacción que se deshizo: la base quedó igual)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
