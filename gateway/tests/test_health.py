import time

import pytest
from conftest import FakePool
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.config import Settings, get_settings
from app.db import get_pool
from app.main import app


@pytest.fixture
def client_with():
    settings = Settings(gateway_instance="gateway-test", db_connect_timeout=0.2, db_password="x")

    def make(pool: FakePool) -> TestClient:
        app.dependency_overrides[get_pool] = lambda: pool
        app.dependency_overrides[get_settings] = lambda: settings
        # Sin `with`: no corre el lifespan, así no se crea un pool real.
        return TestClient(app)

    yield make
    app.dependency_overrides.clear()


def test_health_ok_con_base_sana(client_with):
    response = client_with(FakePool()).get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "instance": "gateway-test", "database": "ok"}


def test_health_503_si_la_base_falla(client_with):
    response = client_with(FakePool(error=OSError("conexión rechazada"))).get("/health")
    assert response.status_code == 503
    assert response.json() == {
        "status": "degraded",
        "instance": "gateway-test",
        "database": "unavailable",
    }


def test_health_503_a_tiempo_si_la_base_no_responde(client_with):
    inicio = time.monotonic()
    response = client_with(FakePool(delay=5)).get("/health")
    assert response.status_code == 503
    assert time.monotonic() - inicio < 1.5


def test_settings_lee_variables_de_entorno(monkeypatch):
    monkeypatch.setenv("DB_HOST", "yb-dev")
    monkeypatch.setenv("DB_PORT", "5444")
    monkeypatch.setenv("GATEWAY_INSTANCE", "gateway-2")
    monkeypatch.setenv("DB_PASSWORD", "secreto")
    settings = Settings()
    assert (settings.db_host, settings.db_port, settings.gateway_instance) == (
        "yb-dev",
        5444,
        "gateway-2",
    )
    assert settings.db_password == "secreto"


def test_settings_exige_la_contrasena(monkeypatch):
    monkeypatch.delenv("DB_PASSWORD", raising=False)
    with pytest.raises(ValidationError):
        Settings()
