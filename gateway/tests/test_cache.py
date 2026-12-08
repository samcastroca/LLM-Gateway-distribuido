"""Caché de respuestas (#24, ADR 0005) con el ledger en memoria; con la base: test_flujo_db."""

import uuid
from decimal import Decimal

import pytest
from conftest import FakeLedger
from fastapi.testclient import TestClient

from app.auth import require_team
from app.cache import CachedResponse, cache_key
from app.config import Settings, get_settings
from app.ledger import get_ledger
from app.main import app
from app.providers import MockProvider
from app.v1 import get_providers

TEAM_ID = uuid.UUID("11111111-2222-3333-4444-555555555555")
HEADERS = {"Authorization": "Bearer sk-gw-prueba"}
MESSAGES = [{"role": "user", "content": "Hola"}]


class Counting(MockProvider):
    def __init__(self):
        super().__init__(0, 0.0)
        self.calls = 0

    async def complete(self, request):
        self.calls += 1
        return await super().complete(request)


@pytest.fixture
def setup():
    def make(ttl_s: int = 300, budget: str = "1"):
        mock, ledger = Counting(), FakeLedger(budget)
        settings = Settings(db_password="x", gateway_instance="gateway-test", cache_ttl_s=ttl_s)
        app.dependency_overrides[require_team] = lambda: TEAM_ID
        app.dependency_overrides[get_ledger] = lambda: ledger
        app.dependency_overrides[get_settings] = lambda: settings
        app.dependency_overrides[get_providers] = lambda: {"mock": mock}
        return TestClient(app), mock, ledger

    yield make
    app.dependency_overrides.clear()


def post(client, content: str = "Hola", **extra):
    body = {"model": "mock", "messages": [{"role": "user", "content": content}], **extra}
    return client.post("/v1/chat/completions", json=body, headers=HEADERS)


def test_la_segunda_peticion_identica_no_llama_al_proveedor_ni_cobra(setup):
    client, mock, ledger = setup()
    primera, segunda = post(client), post(client)
    assert (primera.status_code, segunda.status_code) == (200, 200)
    assert (primera.headers["X-Gateway-Cache"], segunda.headers["X-Gateway-Cache"]) == (
        "miss",
        "hit",
    )
    assert mock.calls == 1
    assert segunda.json()["choices"] == primera.json()["choices"]
    assert segunda.json()["usage"] == primera.json()["usage"]
    assert segunda.json()["model"] == "mock-1"  # el modelo que dio la respuesta original

    cierre = ledger.closed[uuid.UUID(segunda.headers["X-Request-Id"])]
    assert (cierre["provider"], cierre["cost"], cierre["attempts"]) == ("cache", 0, 0)
    assert ledger.logs[uuid.UUID(segunda.headers["X-Request-Id"])] == "success"
    # spent = solo el costo de la primera: el acierto reservó y devolvió todo
    assert ledger.spent == ledger.closed[uuid.UUID(primera.headers["X-Request-Id"])]["cost"]


@pytest.mark.parametrize(
    "cambio",
    [
        {"content": "Hola!"},
        {"max_tokens": 9},
        {"temperature": 0.5},
        {"top_p": 0.9},
        {"stop": ["."]},
    ],
)
def test_cualquier_cambio_de_la_peticion_es_un_fallo_de_cache(setup, cambio):
    client, mock, _ = setup()
    post(client)
    response = post(client, **cambio)
    assert response.headers["X-Gateway-Cache"] == "miss"
    assert mock.calls == 2


def test_apagada_sin_cabecera_y_siempre_llama_al_proveedor(setup):
    client, mock, ledger = setup(ttl_s=0)
    primera, segunda = post(client), post(client)
    assert "X-Gateway-Cache" not in primera.headers
    assert "X-Gateway-Cache" not in segunda.headers
    assert mock.calls == 2
    assert ledger.cache == {}


def test_un_acierto_sin_saldo_igual_es_429(setup):
    client, mock, ledger = setup(budget="0")
    key = cache_key(TEAM_ID, "mock", MESSAGES, 512, None, None, None)
    ledger.cache[key] = CachedResponse("mock", "mock-1", "guardada", "stop", 5, 50)
    response = post(client)
    assert response.status_code == 429
    assert mock.calls == 0
    assert ledger.spent == Decimal(0)


def test_la_clave_separa_equipos_y_es_estable():
    args = ("mock", MESSAGES, 512, None, None, None)
    otro = uuid.UUID(int=1)
    assert cache_key(TEAM_ID, *args) == cache_key(TEAM_ID, *args)
    assert cache_key(TEAM_ID, *args) != cache_key(otro, *args)
    assert len(cache_key(TEAM_ID, *args)) == 64
