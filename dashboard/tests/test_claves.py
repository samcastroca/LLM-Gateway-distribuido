"""Página «API keys» (#58) sin base: la lógica de claves.py y la página con AppTest."""

import hashlib
import uuid
from datetime import UTC, datetime
from pathlib import Path

import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest

import claves
import data

PAGINA = str(Path(__file__).resolve().parents[1] / "app_pages" / "claves.py")
TEAM = uuid.UUID(int=7)
AHORA = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)


class FakeDB:
    """Sustituye data.run: guarda las sentencias y responde como la base."""

    def __init__(self):
        self.claves: list[dict] = []
        self.ejecutadas: list[tuple[str, dict]] = []

    def run(self, sql, params):
        self.ejecutadas.append((sql, params))
        if sql == claves.SQL["equipos"]:
            return pd.DataFrame({"team_id": [TEAM], "equipo": ["soporte"]})
        if sql == claves.SQL["crear"]:
            self.claves.append(
                params
                | {"equipo": "soporte", "estado": "active", "creada": AHORA, "revocada": None}
            )
            return pd.DataFrame({"key_prefix": [params["key_prefix"]]})
        if sql == claves.SQL["revocar"]:
            for k in self.claves:
                if k["key_hash"] == params["key_hash"] and k["estado"] == "active":
                    k["estado"], k["revocada"] = "revoked", AHORA
                    return pd.DataFrame({"key_prefix": [k["key_prefix"]]})
            return pd.DataFrame({"key_prefix": []})
        if sql == claves.SQL["listar"]:
            filas = [
                {
                    "key_hash": k["key_hash"],
                    "equipo": k["equipo"],
                    "prefijo": k["key_prefix"],
                    "estado": k["estado"],
                    "creada": k["creada"],
                    "revocada": k["revocada"],
                }
                for k in self.claves
            ]
            columnas = ["key_hash", "equipo", "prefijo", "estado", "creada", "revocada"]
            return pd.DataFrame(filas, columns=columnas)
        raise AssertionError(f"sentencia inesperada: {sql[:60]}")


@pytest.fixture
def db(monkeypatch):
    fake = FakeDB()
    monkeypatch.setattr(data, "run", fake.run)
    return fake


# --- Lógica ---------------------------------------------------------------------------------------


def test_carga_las_sentencias_de_db_queries_claves():
    assert set(claves.REQUIRED) == {p.stem for p in claves.SQL_DIR.glob("*.sql")}


def test_crear_guarda_solo_el_hash_y_el_prefijo(db):
    clave = claves.crear(TEAM)
    assert clave.startswith("sk-gw-") and len(clave) == 6 + 43
    sql, params = db.ejecutadas[-1]
    assert params == {
        "key_hash": hashlib.sha256(clave.encode()).hexdigest(),
        "team_id": TEAM,
        "key_prefix": clave[:14],
    }
    assert clave not in str(db.ejecutadas)  # la clave completa nunca llega a la base


def test_dos_claves_nunca_son_iguales():
    assert len({claves.nueva_clave() for _ in range(100)}) == 100


def test_revocar_dos_veces(db):
    claves.crear(TEAM)
    key_hash = db.claves[0]["key_hash"]
    assert claves.revocar(key_hash) is True
    assert claves.revocar(key_hash) is False


@pytest.mark.parametrize(
    ("configurada", "intento", "vale"),
    [("secreta", "secreta", True), ("secreta", "otra", False), ("", "", False)],
)
def test_contraseña(monkeypatch, configurada, intento, vale):
    monkeypatch.setenv("DASHBOARD_ADMIN_PASSWORD", configurada)
    assert claves.contraseña_valida(intento) is vale


# --- Página ---------------------------------------------------------------------------------------


def pagina(monkeypatch, password: str) -> AppTest:
    monkeypatch.setenv("DASHBOARD_ADMIN_PASSWORD", password)
    at = AppTest.from_file(PAGINA, default_timeout=30)
    at.run()
    return at


def entrar(at: AppTest, intento: str) -> AppTest:
    at.text_input[0].input(intento)
    at.button[0].click()
    return at.run()


def test_sin_contraseña_configurada_esta_desactivada(monkeypatch, db):
    at = pagina(monkeypatch, "")
    assert "Desactivada" in at.info[0].value
    assert not at.text_input and not db.ejecutadas  # ni formulario ni consultas


def test_contraseña_equivocada_no_entra(monkeypatch, db):
    at = entrar(pagina(monkeypatch, "secreta"), "otra")
    assert at.error[0].value == "Contraseña incorrecta."
    assert not db.ejecutadas


def test_crear_muestra_la_clave_una_vez_y_la_lista_solo_el_prefijo(monkeypatch, db):
    at = entrar(pagina(monkeypatch, "secreta"), "secreta")
    at.button(key="FormSubmitter:crear-Crear clave").click()
    at.run()
    clave = at.code[0].value
    assert clave.startswith("sk-gw-") and db.claves[0]["key_prefix"] == clave[:14]
    tabla = at.dataframe[0].value
    assert list(tabla["prefijo"]) == [clave[:14]] and "key_hash" not in tabla
    assert clave not in tabla.to_string()

    at.run()  # cualquier otra interacción: la clave ya no se vuelve a mostrar
    assert not any(c.value == clave for c in at.code)


def test_revocar_exige_confirmar(monkeypatch, db):
    claves.crear(TEAM)
    at = entrar(pagina(monkeypatch, "secreta"), "secreta")
    at.button(key="FormSubmitter:revocar-Revocar").click()
    at.run()
    assert at.error[0].value == "Marca la casilla para confirmar."
    assert db.claves[0]["estado"] == "active"

    at.checkbox[0].check()
    at.button(key="FormSubmitter:revocar-Revocar").click()
    at.run()
    assert db.claves[0]["estado"] == "revoked"
    assert "revocada" in at.success[0].value
