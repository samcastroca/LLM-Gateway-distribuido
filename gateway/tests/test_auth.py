import re
import uuid
from typing import Annotated

import psycopg
import pytest
from conftest import FakePool
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from app.auth import hash_api_key, require_team
from app.config import Settings, get_settings
from app.db import get_pool
from app.errors import configure_api
from app.sql import SQL

TEAM_ID = uuid.UUID("11111111-2222-3333-4444-555555555555")
KEY = "llmgw_clave-secreta-de-prueba"
# Plazo de reintentos corto: con la base caída, el 503 llega enseguida.
SETTINGS = Settings(db_password="x", db_retry_deadline=0.3)


def make_client(pool: FakePool) -> TestClient:
    """App de prueba con una ruta protegida: las rutas /v1 reales llegan en #10."""
    app = FastAPI()
    configure_api(app)

    @app.get("/protegida")
    async def protegida(team_id: Annotated[uuid.UUID, Depends(require_team)]):
        return {"team_id": str(team_id)}

    app.dependency_overrides[get_pool] = lambda: pool
    app.dependency_overrides[get_settings] = lambda: SETTINGS
    return TestClient(app)


def assert_invalid_api_key(response) -> None:
    assert response.status_code == 401
    assert response.headers["x-should-retry"] == "false"
    request_id = response.headers["X-Request-Id"]
    assert response.json() == {
        "error": {
            "message": f"API key inválida o ausente. (request_id {request_id})",
            "type": "authentication_error",
            "param": None,
            "code": "invalid_api_key",
        }
    }


def test_sin_cabecera_401():
    assert_invalid_api_key(make_client(FakePool()).get("/protegida"))


@pytest.mark.parametrize("valor", ["Basic abc", "Bearer", "Bearer   ", KEY])
def test_cabecera_mal_formada_401(valor):
    pool = FakePool(row=(TEAM_ID,))
    assert_invalid_api_key(make_client(pool).get("/protegida", headers={"Authorization": valor}))
    assert pool.executed == []  # ni siquiera consulta la base


def test_clave_inexistente_401():
    pool = FakePool(row=None)
    response = make_client(pool).get("/protegida", headers={"Authorization": f"Bearer {KEY}"})
    assert_invalid_api_key(response)


def test_clave_revocada_401():
    # La consulta del contrato solo devuelve claves activas: una revocada no trae fila.
    assert "status   = 'active'" in SQL["authenticate"]
    pool = FakePool(row=None)
    response = make_client(pool).get("/protegida", headers={"Authorization": f"Bearer {KEY}"})
    assert_invalid_api_key(response)


def test_clave_valida_devuelve_el_equipo_y_consulta_solo_el_hash():
    pool = FakePool(row=(TEAM_ID,))
    response = make_client(pool).get("/protegida", headers={"Authorization": f"bearer {KEY}"})
    assert response.status_code == 200
    assert response.json() == {"team_id": str(TEAM_ID)}
    assert pool.executed == [(SQL["authenticate"], {"key_hash": hash_api_key(KEY)})]
    assert KEY not in str(pool.executed)


def test_base_caida_503_fail_closed():
    pool = FakePool(error=psycopg.OperationalError("conexión rechazada"))
    response = make_client(pool).get("/protegida", headers={"Authorization": f"Bearer {KEY}"})
    assert response.status_code == 503
    assert response.headers["x-should-retry"] == "true"
    assert response.headers["Retry-After"] == "2"
    assert response.json()["error"]["type"] == "service_unavailable_error"
    assert response.json()["error"]["code"] == "database_unavailable"


@pytest.mark.parametrize("row", [None, (TEAM_ID,)])
def test_la_clave_nunca_aparece_en_la_respuesta(row):
    response = make_client(FakePool(row=row)).get(
        "/protegida", headers={"Authorization": f"Bearer {KEY}"}
    )
    assert KEY not in response.text
    assert KEY not in str(response.headers)


def test_cabeceras_comunes_en_toda_respuesta():
    response = make_client(FakePool()).get("/protegida")
    assert uuid.UUID(response.headers["X-Request-Id"])
    assert response.headers["X-Gateway-Instance"]


def test_hash_api_key_es_sha256_hex():
    # Vector conocido: SHA-256 de "abc".
    assert hash_api_key("abc") == (
        "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
    )
    assert re.fullmatch(r"[0-9a-f]{64}", hash_api_key(KEY))
