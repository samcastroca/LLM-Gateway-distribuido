"""Verificación de integridad de los datos después de una prueba (issue #19).

Comprueba, sobre una sola foto de la base (REPEATABLE READ, solo lectura), las reglas de
docs/modelo-datos.md («Lo que comprueba la verificación de integridad»):

  - spent <= budget, en cada equipo y período;
  - spent = Σ cost (success) + Σ estimated_cost (reserved): nada se cobró sin registro;
  - cost <= estimated_cost en cada success;
  - sin reservas colgadas: ninguna 'reserved' más vieja que --no-cerrada-s;
  - existe request_payloads <=> status = 'success';
  - sin request_id duplicados.

Con --respuestas, además cruza lo que vio el cliente (el CSV de la prueba de carga, #20) con la
base, petición por petición:

  - cada 200 está como 'success', cada 429 como 'rejected_budget' y cada 502 como
    'provider_error'; un 503 nunca como 'success';
  - éxitos en la base (equipos y ventana de la prueba) = respuestas 200 del cliente. La ventana
    es la de las respuestas del CSV con 60 s de margen a cada lado, o --desde y --hasta.

El CSV necesita las columnas request_id (la cabecera X-Request-Id de la respuesta) y status (el
código HTTP; 0 si no hubo respuesta); las demás se ignoran. Desde la raíz del repo:

    uv run --directory scripts verificar_integridad.py [--respuestas respuestas.csv]

Sale con 0 si todo cuadra, 1 si alguna verificación falla (dice cuál) y 2 si no pudo verificar
(sin conexión, CSV ilegible o un equipo que no existe).
"""

import argparse
import csv
import os
import sys
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

import psycopg

# Respuesta del gateway -> estado que debe quedar en request_logs (docs/contrato-api.md).
ESPERADO = {200: "success", 429: "rejected_budget", 502: "provider_error"}
LOTE = 1000  # request_id por consulta al cruzar el CSV
# Margen alrededor de la ventana de la prueba: una petición que el cliente cortó por timeout se
# registró antes o después de las que sí vio.
MARGEN = timedelta(seconds=60)


@dataclass
class Comprobacion:
    nombre: str
    ok: bool
    detalle: str = ""


def leer_respuestas(ruta: Path) -> list[tuple[UUID | None, int]]:
    """(request_id, código HTTP) por fila; request_id None si no hubo respuesta."""
    with open(ruta, newline="", encoding="utf-8-sig") as f:
        lector = csv.DictReader(f)
        faltan = {"request_id", "status"} - set(lector.fieldnames or ())
        if faltan:
            raise ValueError(f"{ruta}: faltan las columnas {', '.join(sorted(faltan))}")
        filas = []
        for n, fila in enumerate(lector, start=2):
            try:
                rid = (fila["request_id"] or "").strip()
                filas.append((UUID(rid) if rid else None, int(fila["status"] or 0)))
            except ValueError as e:
                raise ValueError(f"{ruta}, línea {n}: {e}") from e
        return filas


def _lista(filas: Iterable, maximo: int = 5) -> str:
    filas = list(filas)
    texto = "; ".join(str(f) for f in filas[:maximo])
    return texto + (f"; y {len(filas) - maximo} más" if len(filas) > maximo else "")


def verificar(
    conn: psycopg.Connection,
    *,
    equipos: list[UUID] | None = None,
    respuestas: list[tuple[UUID | None, int]] | None = None,
    no_cerrada_s: int = 120,
    ventana: tuple[datetime | None, datetime | None] = (None, None),
) -> list[Comprobacion]:
    """Todas las comprobaciones, en una transacción REPEATABLE READ de solo lectura.

    Con `equipos`, las cuentas se limitan a esos equipos; los payloads sin registro y los
    duplicados se revisan siempre en toda la base.
    """
    if conn.info.transaction_status != psycopg.pq.TransactionStatus.IDLE:
        raise ValueError("verificar() necesita una conexión sin transacción abierta")
    p = {"equipos": equipos, "no_cerrada_s": no_cerrada_s}
    filtro = "(%(equipos)s::uuid[] IS NULL OR {col} = ANY(%(equipos)s::uuid[]))"
    r: list[Comprobacion] = []
    with conn.transaction():
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")

        # Cuentas por equipo y período. FULL JOIN: un registro de un período que no existe en
        # team_usage también es un descuadre (request_logs no tiene clave foránea).
        cuentas = conn.execute(
            f"""
            WITH logs AS (
                SELECT team_id, period,
                       coalesce(sum(cost) FILTER (WHERE status = 'success'), 0)            AS costos,
                       coalesce(sum(estimated_cost) FILTER (WHERE status = 'reserved'), 0) AS reservado,
                       count(*) FILTER (WHERE status = 'success' AND cost > estimated_cost) AS excedidos
                FROM   request_logs
                WHERE  {filtro.format(col="team_id")}
                GROUP  BY team_id, period
            )
            SELECT coalesce(t.name, coalesce(u.team_id, l.team_id)::text), coalesce(u.period, l.period),
                   u.budget, u.spent, coalesce(l.costos, 0), coalesce(l.reservado, 0),
                   coalesce(l.excedidos, 0)
            FROM   team_usage u
            FULL   JOIN logs l ON l.team_id = u.team_id AND l.period = u.period
            LEFT   JOIN teams t ON t.team_id = coalesce(u.team_id, l.team_id)
            WHERE  {filtro.format(col="coalesce(u.team_id, l.team_id)")}
            ORDER  BY 1, 2
            """,  # noqa: E501
            p,
        ).fetchall()
        excede = [(e, str(per), s, b) for e, per, b, s, *_ in cuentas if s is not None and s > b]
        r.append(
            Comprobacion(
                "spent <= budget en cada equipo y período",
                not excede,
                f"{len(cuentas)} equipos y períodos"
                if not excede
                else "excedidos (equipo, período, spent, budget): " + _lista(excede),
            )
        )
        descuadre = [
            (e, str(per), s, c, res)
            for e, per, _, s, c, res, _ in cuentas
            if s is None or s != c + res
        ]
        total = (sum(c for *_, c, _, _ in cuentas), sum(res for *_, res, _ in cuentas))
        r.append(
            Comprobacion(
                "spent = Σ cost (success) + Σ estimated_cost (reserved)",
                not descuadre,
                f"Σ spent = {sum(s or 0 for *_, s, _, _, _ in cuentas)} = {total[0]} + {total[1]}"
                if not descuadre
                else "no cuadran (equipo, período, spent, Σ cost, Σ reservado; spent None = "
                "registros sin fila en team_usage): " + _lista(descuadre),
            )
        )
        excedidos = sum(x for *_, x in cuentas)
        r.append(
            Comprobacion(
                "cost <= estimated_cost en cada success",
                excedidos == 0,
                f"{excedidos} con costo real mayor que lo reservado" if excedidos else "",
            )
        )

        colgadas, mas_vieja = conn.execute(
            f"""
            SELECT count(*), min(created_at)
            FROM   request_logs
            WHERE  status = 'reserved'
              AND  created_at < now() - make_interval(secs => %(no_cerrada_s)s::int)
              AND  {filtro.format(col="team_id")}
            """,
            p,
        ).fetchone()
        r.append(
            Comprobacion(
                f"sin reservas colgadas ('reserved' de más de {no_cerrada_s} s)",
                colgadas == 0,
                f"{colgadas} sin cerrar, la más vieja de {mas_vieja:%Y-%m-%d %H:%M:%S %Z}. Su "
                "estimación sigue retenida en spent (fail closed): no es dinero perdido, pero "
                "el gateway no cerró esas peticiones"
                if colgadas
                else "",
            )
        )

        sin_payload, payload_de_mas = conn.execute(
            f"""
            SELECT count(*) FILTER (WHERE p.request_id IS NULL AND l.status = 'success'),
                   count(*) FILTER (WHERE p.request_id IS NOT NULL AND l.status <> 'success')
            FROM   request_logs l
            LEFT   JOIN request_payloads p USING (request_id)
            WHERE  {filtro.format(col="l.team_id")}
            """,
            p,
        ).fetchone()
        huerfanos = conn.execute(
            "SELECT count(*) FROM request_payloads p "
            "WHERE NOT EXISTS (SELECT 1 FROM request_logs l WHERE l.request_id = p.request_id)"
        ).fetchone()[0]
        r.append(
            Comprobacion(
                "existe request_payloads <=> status = 'success'",
                (sin_payload, payload_de_mas, huerfanos) == (0, 0, 0),
                f"success sin payload: {sin_payload}, payload de una petición que no es success: "
                f"{payload_de_mas}, payload sin registro: {huerfanos}",
            )
        )

        duplicados = conn.execute(
            """
            SELECT (SELECT count(*) FROM (SELECT 1 FROM request_logs
                                          GROUP BY request_id HAVING count(*) > 1) d),
                   (SELECT count(*) FROM (SELECT 1 FROM request_payloads
                                          GROUP BY request_id HAVING count(*) > 1) d)
            """
        ).fetchone()
        r.append(
            Comprobacion(
                "sin request_id duplicados",
                duplicados == (0, 0),
                f"repetidos en request_logs: {duplicados[0]}, en request_payloads: {duplicados[1]}",
            )
        )

        if respuestas is not None:
            r.extend(_cruzar_respuestas(conn, respuestas, equipos, ventana))
    return r


def _cruzar_respuestas(conn, respuestas, equipos, ventana) -> list[Comprobacion]:
    con_id = [(rid, http) for rid, http in respuestas if rid is not None]
    en_base: dict[UUID, tuple] = {}
    ids = list({rid for rid, _ in con_id})
    for i in range(0, len(ids), LOTE):
        for rid, status, team_id, creada in conn.execute(
            "SELECT request_id, status, team_id, created_at FROM request_logs "
            "WHERE request_id = ANY(%s)",
            (ids[i : i + LOTE],),
        ):
            en_base[rid] = (status, team_id, creada)

    distintos = Counter()
    for rid, http in con_id:
        estado = en_base.get(rid, (None,))[0]
        if http in ESPERADO and estado != ESPERADO[http]:
            distintos[(http, estado or "sin registro")] += 1
        elif http == 503 and estado == "success":
            distintos[(http, estado)] += 1
    por_codigo = Counter(http for _, http in respuestas)
    resultados = [
        Comprobacion(
            "cada respuesta del cliente está en la base con su estado (200 success, 429 "
            "rejected_budget, 502 provider_error; un 503 nunca success)",
            not distintos,
            f"respuestas por código: {dict(sorted(por_codigo.items()))}"
            + (f", {por_codigo[0]} sin respuesta del gateway" if por_codigo[0] else "")
            if not distintos
            else "(código, estado en la base): "
            + ", ".join(f"{h} -> {e}: {n}" for (h, e), n in sorted(distintos.items())),
        )
    ]

    # Éxitos registrados = 200 del cliente, en los equipos y la ventana de la prueba: un success
    # que el cliente no vio (por ejemplo, porque cortó por timeout) también es una diferencia.
    vistos = [en_base[rid] for rid, _ in con_id if rid in en_base]
    doscientos = sum(1 for _, http in con_id if http == 200)
    if not vistos:
        resultados.append(
            Comprobacion(
                "éxitos en la base = respuestas 200 del cliente",
                doscientos == 0,
                "ninguna respuesta del CSV está en la base",
            )
        )
        return resultados
    del_equipo = equipos or list({team for _, team, _ in vistos})
    # La ventana de la prueba: la que se pasó, o la de las respuestas del CSV con un margen.
    desde = ventana[0] or min(c for *_, c in vistos) - MARGEN
    hasta = ventana[1] or max(c for *_, c in vistos) + MARGEN
    exitos = conn.execute(
        "SELECT count(*) FROM request_logs WHERE status = 'success' AND team_id = ANY(%s) "
        "AND created_at BETWEEN %s AND %s",
        (del_equipo, desde, hasta),
    ).fetchone()[0]
    resultados.append(
        Comprobacion(
            "éxitos en la base = respuestas 200 del cliente",
            exitos == doscientos,
            f"{exitos} success en la base y {doscientos} respuestas 200, de {len(del_equipo)} "
            f"equipo(s) entre {desde:%H:%M:%S} y {hasta:%H:%M:%S}",
        )
    )
    return resultados


def imprimir(resultados: list[Comprobacion]) -> None:
    for c in resultados:
        print(
            f"[{'OK ' if c.ok else 'FALLA'}] {c.nombre}" + (f"  ({c.detalle})" if c.detalle else "")
        )
    fallas = [c.nombre for c in resultados if not c.ok]
    print()
    print("TODO OK" if not fallas else f"FALLARON {len(fallas)}: " + " | ".join(fallas))


def instante(texto: str) -> datetime:
    t = datetime.fromisoformat(texto)
    return t if t.tzinfo else t.replace(tzinfo=UTC)


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="verificar_integridad.py", description=__doc__.split("\n")[0])
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=int(os.environ.get("HAPROXY_YSQL_PORT", "15433")))
    p.add_argument("--base", default=os.environ.get("DB_NAME", "yugabyte"))
    p.add_argument("--respuestas", type=Path, help="CSV del cliente con request_id y status")
    p.add_argument("--equipo", action="append", help="limitar a este equipo (se puede repetir)")
    p.add_argument("--no-cerrada-s", type=int, default=120, help="segundos (120)")
    p.add_argument("--desde", type=instante, help="inicio de la prueba (ISO 8601; sin zona, UTC)")
    p.add_argument("--hasta", type=instante, help="fin de la prueba (ISO 8601; sin zona, UTC)")
    args = p.parse_args(argv)

    try:
        respuestas = leer_respuestas(args.respuestas) if args.respuestas else None
    except (OSError, ValueError) as e:
        print(f"error: no se pudo leer el CSV: {e}", file=sys.stderr)
        return 2
    try:
        conn = psycopg.connect(
            host=args.host,
            port=args.port,
            dbname=args.base,
            user=os.environ.get("DB_USER", "yugabyte"),
            password=os.environ.get("DB_PASSWORD", "yugabyte"),
            autocommit=True,  # verificar() abre su propia transacción REPEATABLE READ
            connect_timeout=5,
        )
    except psycopg.OperationalError as e:
        print(f"error: sin conexión a {args.host}:{args.port}/{args.base}: {e}", file=sys.stderr)
        return 2
    with conn:
        equipos = None
        if args.equipo:
            filas = conn.execute(
                "SELECT name, team_id FROM teams WHERE name = ANY(%s)", (args.equipo,)
            ).fetchall()
            faltan = set(args.equipo) - {n for n, _ in filas}
            if faltan:
                print(f"error: no existen los equipos {', '.join(sorted(faltan))}", file=sys.stderr)
                return 2
            equipos = [t for _, t in filas]
        resultados = verificar(
            conn,
            equipos=equipos,
            respuestas=respuestas,
            no_cerrada_s=args.no_cerrada_s,
            ventana=(args.desde, args.hasta),
        )
    imprimir(resultados)
    return 0 if all(c.ok for c in resultados) else 1


if __name__ == "__main__":
    sys.exit(main())
