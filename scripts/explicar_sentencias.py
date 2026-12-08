"""EXPLAIN (ANALYZE, DIST) de cada sentencia de db/queries/ (issue #11).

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


def explicar(conn, nombre: str, params: dict) -> list[str]:
    filas = conn.execute(
        "EXPLAIN (ANALYZE, DIST, COSTS OFF, TIMING OFF, SUMMARY OFF) " + SQL[nombre], params
    ).fetchall()
    return [f[0] for f in filas]


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="explicar_sentencias.py", description=__doc__.split("\n")[0])
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=int(os.environ.get("HAPROXY_YSQL_PORT", "15433")))
    p.add_argument("--base", default="prueba_concurrencia")
    p.add_argument("--nueva", action="store_true", help="base prueba_explain: esquema+seed+ANALYZE")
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
