"""Las consultas del dashboard contra YugabyteDB real. Solo leen.

Se omiten sin DASHBOARD_TEST_DB_PORT. Con el clúster: DASHBOARD_TEST_DB_PORT=15433 uv run pytest
(o 5434 con yb-dev), sobre una base con el esquema y el seed aplicados.
"""

import os
from datetime import UTC, datetime

import pytest

import data

PORT = os.environ.get("DASHBOARD_TEST_DB_PORT")
pytestmark = pytest.mark.skipif(not PORT, reason="sin DASHBOARD_TEST_DB_PORT: no hay base")
SERIE = {"minutos": 60, "paso_s": 60, "team_id": None}
PERIODO = datetime.now(UTC).date().replace(day=1)


@pytest.fixture(autouse=True)
def base(monkeypatch):
    monkeypatch.setenv("DB_HOST", os.environ.get("DASHBOARD_TEST_DB_HOST", "127.0.0.1"))
    monkeypatch.setenv("DB_PORT", PORT)


@pytest.mark.parametrize(
    ("name", "params"),
    [
        ("nodos", {}),
        ("tablets", {}),
        ("gasto", {"period": PERIODO}),
        ("errores", SERIE | {"no_cerrada_s": 120}),
        ("peticiones", SERIE),
        ("latencia", SERIE),
    ],
)
def test_cada_consulta_corre(name, params):
    df = data.query(name, params)
    assert list(df.columns)  # devuelve las columnas que documenta su encabezado


def test_nodos_lista_los_nodos_vivos():
    nodos = data.query("nodos")
    assert len(nodos) >= 1
    assert set(nodos["estado"]) <= {"vivo", "sin respuesta", "caído"}


def test_el_gasto_coincide_con_team_usage():
    gasto = data.query("gasto", {"period": PERIODO})
    with data.connect() as conn:
        filas = conn.execute(
            "SELECT t.name, u.budget, u.spent FROM team_usage u JOIN teams t USING (team_id) "
            "WHERE u.period = %s",
            (PERIODO,),
        ).fetchall()
    assert filas, "sin team_usage en el período: aplicar el seed"
    por_equipo = gasto.set_index("equipo")
    for equipo, budget, spent in filas:
        assert por_equipo.loc[equipo, "presupuesto"] == budget
        assert por_equipo.loc[equipo, "gastado"] == spent  # Decimal exacto, sin redondeo
