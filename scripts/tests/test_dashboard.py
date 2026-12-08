"""Tests de db/queries/dashboard/ (issue #15).

Los unitarios comprueban los criterios del issue sobre el texto: cada consulta documenta qué
devuelve y sus columnas, y ninguna lee request_payloads. Los de integración (fixture `base`, con
YSQL_PRUEBAS_PORT) cargan peticiones con fechas conocidas y comparan cada resultado con el
calculado en Python, además del plan de las series de tiempo.
"""

import re
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from uuid import uuid4

import pytest

RAIZ = Path(__file__).resolve().parents[2]
DASHBOARD = RAIZ / "db" / "queries" / "dashboard"
SQL = {p.stem: p.read_text(encoding="utf-8") for p in sorted(DASHBOARD.glob("*.sql"))}
SERIES = ("errores", "latencia", "peticiones")  # leen request_logs por fecha
INDICE = "request_logs_created_at_idx"
ORIGEN = datetime(2000, 1, 1, tzinfo=UTC)  # el de date_bin en las consultas


def columnas_declaradas(sql: str) -> list[str]:
    """Nombres de la sección «Columnas:» de la cabecera."""
    lineas = sql.splitlines()
    inicio = next(i for i, linea in enumerate(lineas) if linea.startswith("-- Columnas:"))
    nombres = []
    for linea in lineas[inicio + 1 :]:
        m = re.match(r"^--   (\w+)\s", linea)
        if not m:
            break
        nombres.append(m.group(1))
    return nombres


def sin_comentarios(sql: str) -> str:
    sql = re.sub(r"/\*.*?\*/", "", sql, flags=re.S)
    return "\n".join(linea.split("--")[0] for linea in sql.splitlines())


# --- Unitarios -------------------------------------------------------------------------------


def test_estan_las_seis_consultas():
    assert set(SQL) == {"errores", "gasto", "latencia", "nodos", "peticiones", "tablets"}


@pytest.mark.parametrize("nombre", sorted(SQL))
def test_cada_consulta_dice_que_devuelve_y_sus_columnas(nombre):
    assert "-- Dashboard (#15). Devuelve:" in SQL[nombre]
    assert "-- Parámetros:" in SQL[nombre]
    assert len(columnas_declaradas(SQL[nombre])) >= 2


@pytest.mark.parametrize("nombre", sorted(SQL))
def test_ninguna_lee_request_payloads(nombre):
    # Fragmentación vertical: el dashboard nunca toca los textos.
    assert "request_payloads" not in sin_comentarios(SQL[nombre])


@pytest.mark.parametrize("nombre", sorted(SQL))
def test_hint_solo_en_la_primera_linea_y_sin_porcentajes_en_comentarios(nombre):
    lineas = SQL[nombre].splitlines()
    assert all("/*+" not in linea for linea in lineas[1:])
    assert not any("%" in linea for linea in lineas if linea.startswith("--"))


@pytest.mark.parametrize("nombre", SERIES)
def test_las_series_fijan_el_indice_de_fechas(nombre):
    assert SQL[nombre].splitlines()[0] == f"/*+ IndexOnlyScan(request_logs {INDICE}) */"


# --- Integración (con base) ------------------------------------------------------------------

AHORA = datetime.now(UTC)
PARAMS = {"minutos": 60, "paso_s": 60, "no_cerrada_s": 120, "team_id": None}


def ventana(t: datetime, paso_s: int = 60) -> datetime:
    """Inicio de la ventana de t, como date_bin (en microsegundos enteros, sin float)."""
    micro = (t - ORIGEN) // timedelta(microseconds=1)
    return t - timedelta(microseconds=micro % (paso_s * 1_000_000))


def percentil(valores: list[int], q: float) -> float:
    """Igual que percentile_cont: interpolación lineal entre los dos valores más cercanos."""
    v = sorted(valores)
    pos = q * (len(v) - 1)
    bajo = int(pos)
    alto = min(bajo + 1, len(v) - 1)
    return v[bajo] + (v[alto] - v[bajo]) * (pos - bajo)


@pytest.fixture(scope="module")
def datos(base):
    """Dos equipos con peticiones en la última hora (y una de hace 2 h, fuera de la ventana)."""
    equipos = {}
    for nombre, presupuesto in (("dash-a", "10"), ("dash-b", "4")):
        equipos[nombre] = base.execute(
            "INSERT INTO teams (name, monthly_budget) VALUES (%s, %s) RETURNING team_id",
            (nombre, Decimal(presupuesto)),
        ).fetchone()[0]
    periodo = AHORA.date().replace(day=1)
    base.execute(
        "INSERT INTO team_usage (team_id, period, budget, spent) VALUES (%s, %s, 10, 2.5)",
        (equipos["dash-a"], periodo),
    )  # dash-b no abrió el período: el dashboard muestra su monthly_budget y 0 gastado

    a, b = equipos["dash-a"], equipos["dash-b"]
    # (equipo, segundos atrás, status, provider, latency_ms)
    filas = (
        [(a, 50 * 60 + i, "success", "mock", 100 + 10 * i) for i in range(7)]
        + [(a, 50 * 60 + i, "success", "ollama", 900 + 37 * i) for i in range(4)]
        + [(b, 20 * 60 + i, "success", "mock", 205 + 3 * i) for i in range(5)]
        + [(b, 20 * 60 + 10, "rejected_budget", None, 4)]
        + [(b, 20 * 60 + 11, "rejected_budget", None, 5)]
        + [(a, 20 * 60 + 12, "provider_error", None, 3000)]
        + [(a, 300, "reserved", None, None), (b, 10, "reserved", None, None)]
        + [(a, 2 * 3600, "success", "mock", 99999)]  # hace 2 h: fuera de la ventana de 60 min
    )  # fmt: skip
    insertadas = []
    for equipo, atras, status, provider, latencia in filas:
        creada = AHORA - timedelta(seconds=atras)
        exitosa = status == "success"
        base.execute(
            "INSERT INTO request_logs (request_id, team_id, period, model_alias, status, provider,"
            " model, estimated_cost, cost, latency_ms, created_at)"
            " VALUES (%s, %s, %s, 'mock', %s, %s, %s, 0.001, %s, %s, %s)",
            (uuid4(), equipo, periodo, status, provider, provider and f"{provider}-1",
             Decimal("0.0005") if exitosa else 0, latencia, creada),
        )  # fmt: skip
        insertadas.append((equipo, creada, status, provider, latencia))
    return {"equipos": equipos, "filas": insertadas, "periodo": periodo}


def consultar(base, nombre, **params):
    cur = base.execute(SQL[nombre], {**PARAMS, **params})
    return [d.name for d in cur.description], cur.fetchall()


def en_ventana(filas, equipo=None):
    limite = AHORA - timedelta(minutes=60)
    return [f for f in filas if f[1] >= limite and (equipo is None or f[0] == equipo)]


@pytest.mark.parametrize("nombre", sorted(SQL))
def test_devuelve_las_columnas_declaradas(base, datos, nombre):
    params = {"period": datos["periodo"]} if nombre == "gasto" else {}
    columnas, _ = consultar(base, nombre, **params)
    assert columnas == columnas_declaradas(SQL[nombre])


@pytest.mark.parametrize("equipo", [None, "dash-a", "dash-b"])
def test_peticiones_por_ventana_estado_y_proveedor(base, datos, equipo):
    team_id = datos["equipos"].get(equipo)
    _, filas = consultar(base, "peticiones", team_id=team_id)

    esperado = {}
    for _, creada, status, provider, _ in en_ventana(datos["filas"], team_id):
        clave = (ventana(creada), status, provider)
        esperado[clave] = esperado.get(clave, 0) + 1
    assert {(v, e, p): n for v, e, _, p, n in filas} == esperado
    http = {"success": 200, "rejected_budget": 429, "provider_error": 502, "reserved": None}
    assert all(h == http[e] for _, e, h, _, _ in filas)


def test_latencia_p50_y_p95_por_proveedor_y_total(base, datos):
    _, filas = consultar(base, "latencia")

    grupos = {}
    for _, creada, status, provider, latencia in en_ventana(datos["filas"]):
        if status == "success":
            for clave in ((ventana(creada), provider), (ventana(creada), None)):
                grupos.setdefault(clave, []).append(latencia)
    assert {(v, p) for v, p, *_ in filas} == set(grupos)
    for v, p, n, p50, p95 in filas:
        latencias = grupos[(v, p)]
        assert n == len(latencias)
        assert abs(p50 - percentil(latencias, 0.50)) <= 0.5
        assert abs(p95 - percentil(latencias, 0.95)) <= 0.5


def test_errores_separa_en_curso_de_no_cerradas(base, datos):
    _, filas = consultar(base, "errores", no_cerrada_s=120)
    columnas = columnas_declaradas(SQL["errores"])
    total = {c: sum(dict(zip(columnas, f, strict=True))[c] for f in filas) for c in columnas[1:7]}

    assert total == {
        "peticiones": 21, "http_200": 16, "http_429": 2, "http_502": 1,
        "en_curso": 1, "no_cerradas": 1,
    }  # fmt: skip
    for f in filas:
        fila = dict(zip(columnas, f, strict=True))
        pct = (Decimal(100 * fila["http_429"]) / fila["peticiones"]).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )  # round() de PostgreSQL sobre numeric: los empates se alejan del cero
        assert fila["pct_429"] == pct
    # Con un umbral mayor que la reserva más vieja, las dos siguen en curso.
    _, filas = consultar(base, "errores", no_cerrada_s=3600)
    assert sum(f[columnas.index("no_cerradas")] for f in filas) == 0


def test_gasto_por_equipo_frente_al_presupuesto(base, datos):
    _, filas = consultar(base, "gasto", period=datos["periodo"])
    por_equipo = {f[0]: f[2:] for f in filas}

    assert por_equipo["dash-a"] == (Decimal("10"), Decimal("2.5"), Decimal("7.5"), Decimal("25.00"))
    assert por_equipo["dash-b"] == (Decimal("4"), Decimal("0"), Decimal("4"), Decimal("0.00"))
    usado = [f[5] for f in filas]
    assert usado == sorted(usado, reverse=True)  # del que más consumió al que menos


def test_gasto_de_un_mes_sin_periodos_abiertos(base, datos):
    _, filas = consultar(base, "gasto", period=date(1999, 1, 1))
    assert all(f[3] == 0 and f[2] == f[4] for f in filas)


@pytest.mark.parametrize("nombre", SERIES)
@pytest.mark.parametrize("por_equipo", [False, True])
def test_las_series_se_resuelven_solo_con_el_indice(base, datos, nombre, por_equipo):
    team_id = datos["equipos"]["dash-a"] if por_equipo else None
    plan = [
        f[0]
        for f in base.execute(
            "EXPLAIN (COSTS OFF) " + SQL[nombre], {**PARAMS, "team_id": team_id}
        ).fetchall()
    ]
    assert any(f"Index Only Scan using {INDICE} on request_logs" in linea for linea in plan), plan
    assert not any("Seq Scan" in linea for linea in plan), plan


def test_nodos_con_el_cluster_sano(base):
    _, filas = consultar(base, "nodos")
    servidores = {f[0] for f in base.execute("SELECT host FROM yb_servers()").fetchall()}
    tablets = base.execute(
        "SELECT count(*) FROM yb_tablet_metadata WHERE db_name = current_database()"
    ).fetchone()[0]

    assert {f[0] for f in filas} == servidores
    assert all(f[2] == "vivo" and f[7] is None for f in filas)
    assert sum(f[3] for f in filas) == tablets  # cada tablet tiene un líder, en algún nodo


def test_tablets_con_lider_entre_sus_replicas(base):
    _, filas = consultar(base, "tablets")
    assert {"request_logs", "team_usage", INDICE} <= {f[0] for f in filas}
    assert all(f[4] in f[5] for f in filas)
    assert sum(1 for f in filas if f[0] == "request_logs") == 6
