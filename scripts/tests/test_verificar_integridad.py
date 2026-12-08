"""Tests de verificar_integridad.py (issue #19).

Los de integración arman una base consistente con el flujo real (flujo.py) y un CSV con lo que
vio el cliente; después alteran a propósito una fila por caso y comprueban que falle justo la
verificación que corresponde, con código de salida 1. Cada caso deja la fila como estaba.
"""

import csv
from decimal import Decimal
from uuid import uuid4

import psycopg
import pytest
from psycopg.types.json import Jsonb

import verificar_integridad
from flujo import Estadisticas, Peticion, Sesion

CIERRE = dict(
    provider="mock", model="mock-1", prompt_tokens=5, completion_tokens=50,
    cost=Decimal("0.000505"), attempts=1, latency_ms=210,
    messages=[{"role": "user", "content": "Hola"}], response="simulada",
)  # fmt: skip


def escribir_csv(ruta, respuestas):
    with open(ruta, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        # Columnas de más, como las que agregue el locustfile: se ignoran.
        w.writerow(["timestamp", "request_id", "status", "latencia_ms"])
        for rid, http in respuestas:
            w.writerow(["2026-12-08T00:00:00", rid or "", http, 12])
    return ruta


# --- Unitarios -------------------------------------------------------------------------------


def test_leer_respuestas(tmp_path):
    rid = uuid4()
    ruta = escribir_csv(tmp_path / "r.csv", [(rid, 200), (None, 0)])
    assert verificar_integridad.leer_respuestas(ruta) == [(rid, 200), (None, 0)]


def test_leer_respuestas_con_bom(tmp_path):
    ruta = tmp_path / "r.csv"
    rid = uuid4()
    ruta.write_text(f"request_id,status\n{rid},429\n", encoding="utf-8-sig")
    assert verificar_integridad.leer_respuestas(ruta) == [(rid, 429)]


@pytest.mark.parametrize(
    ("contenido", "mensaje"),
    [
        ("request_id,codigo\nx,200\n", "faltan las columnas status"),
        ("request_id,status\nno-es-un-uuid,200\n", "línea 2"),
    ],
)
def test_csv_invalido_sale_con_2(tmp_path, capsys, contenido, mensaje):
    ruta = tmp_path / "r.csv"
    ruta.write_text(contenido, encoding="utf-8")
    assert verificar_integridad.main(["--respuestas", str(ruta)]) == 2
    assert mensaje in capsys.readouterr().err


def test_sin_conexion_sale_con_2(capsys):
    assert verificar_integridad.main(["--port", "1"]) == 2
    assert "sin conexión" in capsys.readouterr().err


# --- Integración (con base) ------------------------------------------------------------------


@pytest.fixture(scope="module")
def prueba(base, tmp_path_factory):
    """Dos equipos con peticiones de cada tipo, hechas con flujo.py, y el CSV del cliente."""

    def conectar():
        return psycopg.connect(
            host="127.0.0.1", port=base.info.port, dbname=base.info.dbname,
            user="yugabyte", password="yugabyte", autocommit=True,
        )  # fmt: skip

    equipos = {}
    for nombre, presupuesto in (("a", "1"), ("b", "0.0025")):
        equipos[nombre] = base.execute(
            "INSERT INTO teams (name, monthly_budget) VALUES (%s, %s) RETURNING team_id, name",
            (f"integridad-{nombre}-{uuid4().hex[:6]}", Decimal(presupuesto)),
        ).fetchone()
    sesion = Sesion(conectar, Estadisticas())
    respuestas = []

    a = [Peticion(equipos["a"][0], Decimal("0.001")) for _ in range(4)]
    for p in a:
        assert sesion.reservar(p)
    for p in a[:3]:
        sesion.cerrar(p, **CIERRE)
        respuestas.append((p.request_id, 200))
    sesion.liberar(a[3], attempts=3, latency_ms=900, error="los 3 fallaron")
    respuestas.append((a[3].request_id, 502))

    b = [Peticion(equipos["b"][0], Decimal("0.001")) for _ in range(3)]
    assert [sesion.reservar(p) for p in b] == [True, True, False]  # la tercera no cabe: 429
    for p in b[:2]:
        sesion.cerrar(p, **CIERRE)
        respuestas.append((p.request_id, 200))
    respuestas.append((b[2].request_id, 429))
    respuestas.append((None, 0))  # una petición sin respuesta del gateway (timeout del cliente)
    sesion.descartar()

    csv_ok = escribir_csv(tmp_path_factory.mktemp("csv") / "respuestas.csv", respuestas)
    return {
        "base": base,
        "equipos": equipos,
        "exitosas": [p.request_id for p in a[:3] + b[:2]],
        "respuestas": respuestas,
        "csv": csv_ok,
        "args": ["--port", str(base.info.port), "--base", base.info.dbname],
    }


def correr(prueba, capsys, *extra, csv_path=None):
    codigo = verificar_integridad.main(
        prueba["args"] + ["--respuestas", str(csv_path or prueba["csv"])] + list(extra)
    )
    return codigo, capsys.readouterr().out


def fallas(salida: str) -> list[str]:
    return [linea for linea in salida.splitlines() if linea.startswith("[FALLA]")]


def test_todo_cuadra(prueba, capsys):
    codigo, salida = correr(prueba, capsys)
    assert codigo == 0, salida
    assert "TODO OK" in salida
    assert "respuestas por código: {0: 1, 200: 5, 429: 1, 502: 1}" in salida
    assert "5 success en la base y 5 respuestas 200, de 2 equipo(s)" in salida


def test_limitado_a_un_equipo(prueba, capsys):
    a = prueba["equipos"]["a"][1]
    codigo, salida = correr(prueba, capsys, "--equipo", a)
    assert codigo == 1  # los 200 del equipo b no son éxitos del equipo a...
    assert [f.split("  (")[0] for f in fallas(salida)] == [
        "[FALLA] éxitos en la base = respuestas 200 del cliente"
    ]
    assert "3 success en la base y 5 respuestas 200, de 1 equipo(s)" in salida
    a_solo = [(r, h) for r, h in prueba["respuestas"] if h != 200 or r in prueba["exitosas"][:3]]
    codigo, salida = correr(
        prueba,
        capsys,
        "--equipo",
        a,
        csv_path=escribir_csv(prueba["csv"].with_name("a.csv"), a_solo),
    )
    assert codigo == 0, salida  # ...y con el CSV de ese equipo, cuadra


def test_equipo_inexistente_sale_con_2(prueba, capsys):
    assert verificar_integridad.main(prueba["args"] + ["--equipo", "no-existe"]) == 2
    assert "no existen los equipos no-existe" in capsys.readouterr().err


# Cada caso: (alterar, revertir, verificación que debe fallar). Reciben la conexión y la prueba.
def _spent_de_mas(c, p, signo):
    c.execute(
        f"UPDATE team_usage SET spent = spent {signo} 0.000000000001 WHERE team_id = %s",
        (p["equipos"]["a"][0],),
    )


def _budget(c, p, valor):
    c.execute("UPDATE team_usage SET budget = %s WHERE team_id = %s", (valor, p["equipos"]["a"][0]))


def _sin_payload(c, p, guardado):
    rid = p["exitosas"][0]
    if guardado is None:
        fila = c.execute(
            "SELECT messages, response FROM request_payloads WHERE request_id = %s", (rid,)
        ).fetchone()
        c.execute("DELETE FROM request_payloads WHERE request_id = %s", (rid,))
        return fila
    c.execute(
        "INSERT INTO request_payloads (request_id, messages, response) VALUES (%s, %s, %s)",
        (rid, Jsonb(guardado[0]), guardado[1]),
    )


def _status(c, p, status_y_costo):
    c.execute(
        "UPDATE request_logs SET status = %s, cost = %s WHERE request_id = %s",
        (*status_y_costo, p["exitosas"][1]),
    )


def _costo(c, p, costo):
    c.execute("UPDATE request_logs SET cost = %s WHERE request_id = %s", (costo, p["exitosas"][2]))


def _colgada(c, p, rid):
    team = p["equipos"]["a"][0]
    if rid is None:  # una reserva de hace 1 h que nunca se cerró, con su estimación en spent
        rid = uuid4()
        c.execute(
            "INSERT INTO request_logs (request_id, team_id, period, model_alias, status,"
            " estimated_cost, created_at) SELECT %s, team_id, period, 'mock', 'reserved', 0.001,"
            " now() - interval '1 hour' FROM team_usage WHERE team_id = %s",
            (rid, team),
        )
        c.execute("UPDATE team_usage SET spent = spent + 0.001 WHERE team_id = %s", (team,))
        return rid
    c.execute("DELETE FROM request_logs WHERE request_id = %s", (rid,))
    c.execute("UPDATE team_usage SET spent = spent - 0.001 WHERE team_id = %s", (team,))


CASOS = {
    "spent alterado en un centavo de billonésima": (
        lambda c, p: _spent_de_mas(c, p, "+"),
        lambda c, p, _: _spent_de_mas(c, p, "-"),
        "spent = Σ cost (success) + Σ estimated_cost (reserved)",
    ),
    "presupuesto por debajo del gasto": (
        lambda c, p: _budget(c, p, Decimal("0.001")),
        lambda c, p, _: _budget(c, p, Decimal("1")),
        "spent <= budget en cada equipo y período",
    ),
    "payload borrado": (
        lambda c, p: _sin_payload(c, p, None),
        lambda c, p, guardado: _sin_payload(c, p, guardado),
        "existe request_payloads <=> status = 'success'",
    ),
    "una exitosa marcada como provider_error": (
        lambda c, p: _status(c, p, ("provider_error", 0)),
        lambda c, p, _: _status(c, p, ("success", CIERRE["cost"])),
        "cada respuesta del cliente está en la base con su estado",
    ),
    "costo real mayor que lo reservado": (
        lambda c, p: _costo(c, p, Decimal("0.002")),
        lambda c, p, _: _costo(c, p, CIERRE["cost"]),
        "cost <= estimated_cost en cada success",
    ),
    "reserva de hace una hora sin cerrar": (
        lambda c, p: _colgada(c, p, None),
        lambda c, p, rid: _colgada(c, p, rid),
        "sin reservas colgadas",
    ),
}


@pytest.mark.parametrize("caso", list(CASOS))
def test_detecta_una_fila_alterada(prueba, capsys, caso):
    alterar, revertir, esperada = CASOS[caso]
    c = prueba["base"]
    guardado = alterar(c, prueba)
    try:
        codigo, salida = correr(prueba, capsys)
    finally:
        revertir(c, prueba, guardado)
    assert codigo == 1, salida
    assert any(f.startswith(f"[FALLA] {esperada}") for f in fallas(salida)), salida
    assert "FALLARON" in salida
    assert correr(prueba, capsys)[0] == 0  # revertido: vuelve a cuadrar


def test_detecta_un_200_que_la_base_no_tiene(prueba, capsys):
    ruta = escribir_csv(
        prueba["csv"].with_name("de_mas.csv"), prueba["respuestas"] + [(uuid4(), 200)]
    )
    codigo, salida = correr(prueba, capsys, csv_path=ruta)
    assert codigo == 1
    assert "200 -> sin registro: 1" in salida
    assert "6 respuestas 200" in salida  # y la cuenta tampoco da


def test_detecta_un_exito_que_el_cliente_no_vio(prueba, capsys):
    sin_uno = [r for r in prueba["respuestas"] if r[0] != prueba["exitosas"][0]]
    codigo, salida = correr(
        prueba, capsys, csv_path=escribir_csv(prueba["csv"].with_name("menos.csv"), sin_uno)
    )
    assert codigo == 1
    assert [f.split("  (")[0] for f in fallas(salida)] == [
        "[FALLA] éxitos en la base = respuestas 200 del cliente"
    ]
    assert "5 success en la base y 4 respuestas 200" in salida


def test_un_503_registrado_como_success_falla(prueba, capsys):
    con_503 = [(r, 503 if r == prueba["exitosas"][0] else h) for r, h in prueba["respuestas"]]
    codigo, salida = correr(
        prueba, capsys, csv_path=escribir_csv(prueba["csv"].with_name("503.csv"), con_503)
    )
    assert codigo == 1
    assert "503 -> success: 1" in salida


def test_ventana_explicita(prueba, capsys):
    # Con una ventana que no contiene la prueba, los éxitos del CSV no están en ella.
    codigo, salida = correr(prueba, capsys, "--desde", "2000-01-01", "--hasta", "2000-01-02")
    assert codigo == 1
    assert "0 success en la base y 5 respuestas 200" in salida
