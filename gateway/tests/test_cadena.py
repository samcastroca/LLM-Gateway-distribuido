"""Cadena de conmutación de /v1/chat/completions con proveedores simulados (issue #16)."""

import uuid
from decimal import Decimal

import pytest
from conftest import FakeLedger
from fastapi.testclient import TestClient

from app.auth import require_team
from app.billing import Price, estimate_cost
from app.config import Settings, get_settings
from app.ledger import get_ledger
from app.main import app
from app.providers import MockProvider, ProviderError
from app.v1 import get_providers

TEAM_ID = uuid.UUID("11111111-2222-3333-4444-555555555555")
HEADERS = {"Authorization": "Bearer sk-gw-prueba"}
SETTINGS = Settings(db_password="x", gateway_instance="gateway-test")
MESSAGES = [{"role": "user", "content": "Hola"}]
# Precios del seed: Gemini cuesta, Ollama no, el mock es ficticio.
PRICES = {
    ("gemini", "gemini-3.5-flash-lite"): Price(Decimal("0.3"), Decimal("2.5")),
    ("ollama", "llama3.2:1b"): Price(Decimal("0"), Decimal("0")),
    ("mock", "mock-1"): Price(Decimal("1"), Decimal("10")),
}


class Failing:
    def __init__(self, name: str):
        self.name = name
        self.calls = 0

    async def complete(self, request):
        self.calls += 1
        raise ProviderError(self.name, "HTTP 401 (API_KEY_INVALID)")


class Answering(MockProvider):
    def __init__(self, name: str):
        super().__init__(0, 0.0)
        self.name = name
        self.calls = 0

    async def complete(self, request):
        self.calls += 1
        return await super().complete(request)


@pytest.fixture
def chain():
    """Arma el cliente con los proveedores dados para la cadena de chat-default."""
    ledger = FakeLedger(prices=PRICES)

    def make(gemini, ollama, mock) -> tuple[TestClient, FakeLedger]:
        app.dependency_overrides[require_team] = lambda: TEAM_ID
        app.dependency_overrides[get_ledger] = lambda: ledger
        app.dependency_overrides[get_settings] = lambda: SETTINGS
        app.dependency_overrides[get_providers] = lambda: {
            "gemini": gemini,
            "ollama": ollama,
            "mock": mock,
        }
        return TestClient(app), ledger

    yield make
    app.dependency_overrides.clear()


def post(client: TestClient, model: str = "chat-default"):
    return client.post(
        "/v1/chat/completions",
        json={"model": model, "messages": MESSAGES, "max_tokens": 20},
        headers=HEADERS,
    )


def test_el_primero_responde_y_no_se_prueba_el_resto(chain):
    gemini, ollama, mock = Answering("gemini"), Answering("ollama"), Answering("mock")
    client, ledger = chain(gemini, ollama, mock)
    response = post(client)
    assert response.status_code == 200
    assert (gemini.calls, ollama.calls, mock.calls) == (1, 0, 0)
    cierre = next(iter(ledger.closed.values()))
    assert (cierre["provider"], cierre["model"], cierre["attempts"]) == (
        "gemini",
        "gemini-3.5-flash-lite",
        1,
    )


def test_el_primero_falla_y_responde_el_segundo(chain):
    gemini, ollama, mock = Failing("gemini"), Answering("ollama"), Answering("mock")
    client, ledger = chain(gemini, ollama, mock)
    response = post(client)
    assert response.status_code == 200
    assert response.json()["model"] == "llama3.2:1b"
    assert (gemini.calls, ollama.calls, mock.calls) == (1, 1, 0)
    cierre = next(iter(ledger.closed.values()))
    assert (cierre["provider"], cierre["attempts"]) == ("ollama", 2)
    assert cierre["cost"] == 0  # se cobra con el precio de quien respondió: Ollama es gratis
    assert ledger.spent == 0


def test_todos_fallan_502_y_reserva_liberada(chain):
    client, ledger = chain(Failing("gemini"), Failing("ollama"), Failing("mock"))
    response = post(client)
    assert response.status_code == 502
    assert response.json()["error"]["code"] == "all_providers_failed"
    assert ledger.spent == 0
    assert list(ledger.logs.values()) == ["provider_error"]
    liberacion = next(iter(ledger.closed.values()))
    assert liberacion["attempts"] == 3
    assert liberacion["error"].count("HTTP 401") == 3  # un resumen por eslabón


def test_la_estimacion_usa_el_precio_maximo_de_la_cadena(chain):
    reservas = []

    class Spy(FakeLedger):
        async def reserve(self, r, latency_ms):
            reservas.append(r.estimated_cost)
            return await super().reserve(r, latency_ms)

    client, _ = chain(Failing("gemini"), Answering("ollama"), Answering("mock"))
    app.dependency_overrides[get_ledger] = lambda: Spy(prices=PRICES)
    post(client)
    # Máximo de entrada: mock (1); máximo de salida: mock (10). Ni Gemini ni Ollama los superan.
    assert reservas == [estimate_cost(MESSAGES, 20, Price(Decimal("1"), Decimal("10")), 16)]


def test_alias_de_un_solo_eslabon(chain):
    gemini, ollama, mock = Answering("gemini"), Answering("ollama"), Answering("mock")
    client, _ = chain(gemini, ollama, mock)
    assert post(client, "ollama").json()["model"] == "llama3.2:1b"
    assert (gemini.calls, ollama.calls, mock.calls) == (0, 1, 0)
