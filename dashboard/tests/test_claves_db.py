"""Administración de claves (#58) contra YugabyteDB real, en una base propia que se borra al final.

Se omite sin DASHBOARD_TEST_DB_PORT; con yb-dev: DASHBOARD_TEST_DB_PORT=5434 uv run pytest.
"""

import hashlib
import os
import uuid
from pathlib import Path

import psycopg
import pytest

import claves

PORT = os.environ.get("DASHBOARD_TEST_DB_PORT")
HOST = os.environ.get("DASHBOARD_TEST_DB_HOST", "127.0.0.1")
DB = Path(__file__).resolve().parents[2] / "db"
pytestmark = pytest.mark.skipif(not PORT, reason="sin DASHBOARD_TEST_DB_PORT: no hay base")


def connect(dbname: str) -> psycopg.Connection:
    return psycopg.connect(
        host=HOST, port=int(PORT), dbname=dbname, user="yugabyte", password="yugabyte",
        autocommit=True,
    )  # fmt: skip


@pytest.fixture
def base(monkeypatch):
    name = f"dash_test_{uuid.uuid4().hex[:10]}"
    with connect("yugabyte") as admin:
        admin.execute(f"CREATE DATABASE {name}")
    try:
        with connect(name) as conn:
            for archivo in ("schema.sql", "seed.sql"):
                conn.execute((DB / archivo).read_text(encoding="utf-8"))
        monkeypatch.setenv("DB_HOST", HOST)
        monkeypatch.setenv("DB_PORT", PORT)
        monkeypatch.setenv("DB_NAME", name)
        yield name
    finally:
        with connect("yugabyte") as admin:
            admin.execute(f"DROP DATABASE IF EXISTS {name}")


def test_crear_listar_y_revocar(base):
    equipos = claves.equipos()
    assert {"soporte", "marketing", "herramientas-internas"} <= set(equipos["equipo"])
    team_id = equipos.loc[equipos["equipo"] == "soporte", "team_id"].iloc[0]

    clave = claves.crear(team_id)
    key_hash = hashlib.sha256(clave.encode()).hexdigest()
    with connect(base) as conn:
        fila = conn.execute(
            "SELECT team_id, key_prefix, status FROM api_keys WHERE key_hash = %s", (key_hash,)
        ).fetchone()
    assert fila == (team_id, clave[:14], "active")

    lista = claves.listar()
    assert list(lista.columns) == ["key_hash", "equipo", "prefijo", "estado", "creada", "revocada"]
    assert lista.iloc[0][["equipo", "prefijo", "estado"]].tolist() == [
        "soporte",
        clave[:14],
        "active",
    ]
    assert clave not in lista.to_string()

    assert claves.revocar(key_hash) is True
    assert claves.revocar(key_hash) is False
    assert claves.listar().iloc[0]["estado"] == "revoked"
