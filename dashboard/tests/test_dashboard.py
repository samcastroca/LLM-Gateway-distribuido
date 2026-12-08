import re
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pandas as pd
import psycopg
import pytest
from streamlit.testing.v1 import AppTest

import data
from data import QUERIES, REQUIRED, DatabaseUnavailable, parameters

APP = str(Path(__file__).resolve().parents[1] / "app_pages" / "monitoreo.py")
SERIE = {"minutos", "paso_s", "team_id"}
# Parámetros que la app pasa a cada consulta: deben ser exactamente los del archivo .sql.
APP_PARAMS = {
    "nodos": set(),
    "tablets": set(),
    "gasto": {"period"},
    "errores": SERIE | {"no_cerrada_s"},
    "peticiones": SERIE,
    "latencia": SERIE,
}


def test_carga_todas_las_consultas_del_dashboard():
    assert set(REQUIRED) <= set(QUERIES)
    assert set(QUERIES) == {p.stem for p in data.QUERIES_DIR.glob("*.sql")}


@pytest.mark.parametrize("name", sorted(APP_PARAMS))
def test_la_app_pasa_los_parametros_de_cada_consulta(name):
    assert parameters(name) == APP_PARAMS[name]


def test_sin_sql_duplicado_en_el_codigo():
    """El SQL vive solo en db/queries/: el código no tiene sentencias propias."""
    for archivo in (
        "app.py",
        "data.py",
        "claves.py",
        "app_pages/monitoreo.py",
        "app_pages/claves.py",
    ):
        texto = (Path(data.__file__).parent / archivo).read_text(encoding="utf-8")
        assert not re.search(r"\bSELECT\b|\bFROM\s+\w", texto), archivo


def test_falta_un_parametro():
    with pytest.raises(ValueError, match="period"):
        data.query("gasto", {})


def test_base_caida_es_database_unavailable(monkeypatch):
    def connect():
        raise psycopg.OperationalError("connection failed: server closed the connection")

    monkeypatch.setattr(data, "connect", connect)
    with pytest.raises(DatabaseUnavailable, match="connection failed"):
        data.query("nodos")


# --- La app, con la base sustituida ------------------------------------------------------------

AHORA = datetime.now(UTC).replace(microsecond=0)
VENTANAS = [AHORA - timedelta(seconds=5 * i) for i in (2, 1, 0)]
EJEMPLO = {
    "nodos": pd.DataFrame(
        {
            "nodo": ["yb-node-1", "yb-node-2", "yb-node-3"],
            "zona": ["zone1", None, "zone3"],
            "estado": ["vivo", "caído", "vivo"],
            "lideres": [10, 0, 11],
            "replicas": [21, 21, 21],
            "conexiones": [4, None, 3],
            "memoria_mb": [300, None, 310],
            "error": [None, "timed out", None],
        }
    ),
    "tablets": pd.DataFrame(
        {
            "tabla": ["request_logs", "request_logs"],
            "tablet_id": ["a", "b"],
            "hash_desde": [0, 32768],
            "hash_hasta": [32768, 65536],
            "lider": ["yb-node-1", None],
            "replicas": [["yb-node-1"], ["yb-node-3"]],
        }
    ),
    "gasto": pd.DataFrame(
        {
            "equipo": ["herramientas-internas", "soporte"],
            "team_id": [
                "11111111-2222-3333-4444-555555555555",
                "22222222-2222-3333-4444-555555555555",
            ],
            "presupuesto": [Decimal("1.000000000000"), Decimal("50.000000000000")],
            "gastado": [Decimal("0.000112900000"), Decimal("0.917585000000")],
            "disponible": [Decimal("0.994445000000"), Decimal("49.082415000000")],
            "pct_usado": [Decimal("0.56"), Decimal("1.84")],
        }
    ),
    "errores": pd.DataFrame(
        {
            "ventana": VENTANAS,
            "peticiones": [120, 7, 90],
            "http_200": [118, 7, 85],
            "http_429": [2, 0, 5],
            "http_502": [0, 0, 0],
            "en_curso": [0, 0, 0],
            "no_cerradas": [0, 0, 0],
            "pct_429": [1.67, 0, 5.56],
            "pct_502": [0, 0, 0],
            "pct_no_cerradas": [0, 0, 0],
        }
    ),
    "peticiones": pd.DataFrame(
        {
            "ventana": VENTANAS,
            "estado": ["success"] * 3,
            "http": [200] * 3,
            "proveedor": ["mock", "mock", "gemini"],
            "peticiones": [118, 7, 85],
        }
    ),
    "latencia": pd.DataFrame(
        {
            "ventana": VENTANAS * 2,
            "proveedor": [None] * 3 + ["mock"] * 3,
            "peticiones": [118, 7, 85] * 2,
            "p50_ms": [290, 15400, 300] * 2,
            "p95_ms": [630, 20500, 610] * 2,
        }
    ),
}


def run_app(fake_query) -> AppTest:
    at = AppTest.from_file(APP, default_timeout=30)
    data_module = __import__("data")
    original = data_module.query
    data_module.query = fake_query
    try:
        at.run()
    finally:
        data_module.query = original
    return at


def test_la_app_muestra_los_paneles_con_datos():
    at = run_app(lambda name, params=None: EJEMPLO[name].copy())
    assert not at.exception
    assert [s.value for s in at.subheader][:3] == [
        "Clúster YugabyteDB",
        "Peticiones",
        "Latencia de las peticiones exitosas",
    ]
    textos = " ".join(m.value for m in at.markdown)
    assert "yb-node-2" in textos and "caído" in textos
    # El gasto se muestra con el NUMERIC exacto de la base, sin redondear.
    gasto = at.dataframe[-1].value
    assert list(gasto["Gastado"]) == ["US$ 0.0001129", "US$ 0.917585"]
    assert list(gasto["Presupuesto"]) == ["US$ 1", "US$ 50"]
    assert not at.warning


def test_con_la_base_caida_cada_panel_avisa_sin_romperse():
    def caida(name, params=None):
        raise DatabaseUnavailable("connection failed")

    at = run_app(caida)
    assert not at.exception
    avisos = [w.value for w in at.warning]
    for panel in ("Nodos", "Tráfico", "Latencia", "Gasto"):
        assert any(aviso.startswith(f"**{panel}: la base no responde.") for aviso in avisos), panel
