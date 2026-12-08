import uuid
from decimal import Decimal

import openai
import psycopg
import pytest
from conftest import FakeLedger, FakePool
from fastapi.testclient import TestClient

from app.auth import require_team
from app.config import Settings, get_settings
from app.db import get_pool
from app.ledger import get_ledger
from app.main import app
from app.providers import MockProvider
from app.providers.mock import COMPLETION_TOKENS
from app.retry import with_retries
from app.v1 import get_providers

TEAM_ID = uuid.UUID("11111111-2222-3333-4444-555555555555")
HEADERS = {"Authorization": "Bearer sk-gw-prueba"}
SETTINGS = Settings(
    db_password="x", gateway_instance="gateway-test", default_max_tokens=512, max_tokens_limit=4096
)


def body(**extra) -> dict:
    return {"model": "mock", "messages": [{"role": "user", "content": "Hola"}], **extra}


@pytest.fixture
def client():
    yield from make_client(MockProvider(0, 0.0))


@pytest.fixture
def failing_client():
    yield from make_client(MockProvider(0, 1.0))


def make_client(mock: MockProvider, ledger: FakeLedger | None = None):
    # La autenticación real tiene sus propios tests (test_auth.py); aquí se da por resuelta.
    # La base se sustituye por un ledger en memoria; el flujo real está en test_flujo_db.py.
    ledger = ledger or FakeLedger()
    app.dependency_overrides[require_team] = lambda: TEAM_ID
    app.dependency_overrides[get_ledger] = lambda: ledger
    app.dependency_overrides[get_settings] = lambda: SETTINGS
    app.dependency_overrides[get_providers] = lambda: {"mock": mock}
    yield TestClient(app)  # sin `with`: no corre el lifespan ni se abre un pool real
    app.dependency_overrides.clear()


def assert_error(response, status: int, code: str, param: str | None) -> dict:
    assert response.status_code == status, response.text
    error = response.json()["error"]
    assert (error["code"], error["param"]) == (code, param)
    assert response.headers["X-Request-Id"] in error["message"]
    return error


def test_respuesta_valida_con_usage(client):
    response = client.post("/v1/chat/completions", json=body(), headers=HEADERS)
    assert response.status_code == 200
    data = response.json()
    assert data["id"] == f"chatcmpl-{response.headers['X-Request-Id']}"
    assert data["object"] == "chat.completion"
    assert data["model"] == "mock-1"  # modelo real, no el alias
    assert data["choices"][0]["message"]["role"] == "assistant"
    assert data["choices"][0]["finish_reason"] == "stop"
    usage = data["usage"]
    assert usage["completion_tokens"] == COMPLETION_TOKENS
    assert usage["total_tokens"] == usage["prompt_tokens"] + usage["completion_tokens"]
    assert response.headers["X-Gateway-Instance"]


@pytest.mark.parametrize(
    ("extra", "limite"),
    [
        ({}, 512),  # por defecto
        ({"max_tokens": 9}, 9),
        ({"max_completion_tokens": 7, "max_tokens": 9}, 7),  # manda max_completion_tokens
    ],
)
def test_limite_de_salida_efectivo_se_envia_al_proveedor(extra, limite):
    sent = []

    class Spy(MockProvider):
        async def complete(self, request):
            sent.append(request)
            return await super().complete(request)

    for test_client in make_client(Spy(0, 0.0)):
        test_client.post("/v1/chat/completions", json=body(**extra), headers=HEADERS)
    assert sent[0].max_tokens == limite
    assert sent[0].model == "mock-1"


def test_stream_400(client):
    response = client.post("/v1/chat/completions", json=body(stream=True), headers=HEADERS)
    error = assert_error(response, 400, "stream_not_supported", "stream")
    assert error["type"] == "invalid_request_error"
    assert response.headers["x-should-retry"] == "false"


def test_stream_false_se_acepta(client):
    response = client.post("/v1/chat/completions", json=body(stream=False), headers=HEADERS)
    assert response.status_code == 200


def test_alias_desconocido_404(client):
    response = client.post(
        "/v1/chat/completions", json=body(model="gpt-desconocido"), headers=HEADERS
    )
    assert_error(response, 404, "model_not_found", "model")


@pytest.mark.parametrize(
    ("extra", "param"),
    [
        ({"n": 2}, "n"),
        ({"function_call": "auto"}, "function_call"),  # la forma antigua de las herramientas
        ({"functions": [{"name": "f"}]}, "functions"),
    ],
)
def test_parametros_no_soportados_400(client, extra, param):
    response = client.post("/v1/chat/completions", json=body(**extra), headers=HEADERS)
    assert_error(response, 400, "unsupported_parameter", param)


@pytest.mark.parametrize("field", ["max_completion_tokens", "max_tokens"])
def test_limite_de_salida_demasiado_grande_400(client, field):
    response = client.post("/v1/chat/completions", json=body(**{field: 4097}), headers=HEADERS)
    assert_error(response, 400, "max_tokens_too_large", field)


@pytest.mark.parametrize(
    ("payload", "param"),
    [
        ({"messages": [{"role": "user", "content": "Hola"}]}, "model"),
        ({"model": "mock", "messages": []}, "messages"),
        ({"model": "mock", "messages": [{"role": "developer", "content": "x"}]}, "messages.0.role"),
        (
            {"model": "mock", "messages": [{"role": "user", "content": [{"type": "text"}]}]},
            "messages.0.content",
        ),
    ],
)
def test_peticion_invalida_400_no_422(client, payload, param):
    response = client.post("/v1/chat/completions", json=payload, headers=HEADERS)
    assert_error(response, 400, "invalid_request", param)


def test_json_mal_formado_400(client):
    response = client.post(
        "/v1/chat/completions",
        content=b"{no es json",
        headers={**HEADERS, "Content-Type": "application/json"},
    )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_request"


def test_campos_desconocidos_se_ignoran(client):
    response = client.post(
        "/v1/chat/completions", json=body(user="u1", seed=3, logprobs=False), headers=HEADERS
    )
    assert response.status_code == 200


def test_proveedor_falla_502(failing_client):
    response = failing_client.post("/v1/chat/completions", json=body(), headers=HEADERS)
    error = assert_error(response, 502, "all_providers_failed", None)
    assert error["type"] == "api_error"
    assert "x-should-retry" not in response.headers


def test_presupuesto_insuficiente_429():
    ledger = FakeLedger(budget="0.000001")
    for test_client in make_client(MockProvider(0, 0.0), ledger):
        response = test_client.post("/v1/chat/completions", json=body(), headers=HEADERS)
    error = assert_error(response, 429, "budget_exceeded", None)
    assert error["type"] == "insufficient_quota"
    assert response.headers["x-should-retry"] == "false"
    assert ledger.spent == 0
    assert list(ledger.logs.values()) == ["rejected_budget"]


def test_exito_cobra_el_costo_real_y_cierra():
    ledger = FakeLedger()
    for test_client in make_client(MockProvider(0, 0.0), ledger):
        response = test_client.post("/v1/chat/completions", json=body(), headers=HEADERS)
    usage = response.json()["usage"]
    # mock-1: US$1 por millón de entrada y US$10 por millón de salida.
    expected = (Decimal(usage["prompt_tokens"]) + 10 * usage["completion_tokens"]) / 1_000_000
    assert ledger.spent == expected
    request_id = uuid.UUID(response.headers["X-Request-Id"])
    assert ledger.logs == {request_id: "success"}


def test_proveedor_falla_libera_la_reserva():
    ledger = FakeLedger()
    for test_client in make_client(MockProvider(0, 1.0), ledger):
        test_client.post("/v1/chat/completions", json=body(), headers=HEADERS)
    assert ledger.spent == 0
    assert list(ledger.logs.values()) == ["provider_error"]


class FlakyLedger(FakeLedger):
    """Ledger cuya reserva falla con errores reales de la base antes de funcionar."""

    def __init__(self, failures: int):
        super().__init__()
        self.failures = failures

    async def reserve(self, r, latency_ms):
        async def operation():
            if self.failures:
                self.failures -= 1
                raise psycopg.errors.SerializationFailure("could not serialize access")
            return await FakeLedger.reserve(self, r, latency_ms)

        return await with_retries(operation, deadline=0.3)


def test_error_transitorio_y_despues_exito_200():
    ledger = FlakyLedger(failures=1)
    for test_client in make_client(MockProvider(0, 0.0), ledger):
        response = test_client.post("/v1/chat/completions", json=body(), headers=HEADERS)
    assert response.status_code == 200
    assert list(ledger.logs.values()) == ["success"]


def test_base_caida_persistente_503_sin_cobrar():
    ledger = FlakyLedger(failures=10_000)
    for test_client in make_client(MockProvider(0, 0.0), ledger):
        response = test_client.post("/v1/chat/completions", json=body(), headers=HEADERS)
    error = assert_error(response, 503, "database_unavailable", None)
    assert error["type"] == "service_unavailable_error"
    assert response.headers["Retry-After"] == "2"
    assert ledger.spent == 0 and ledger.logs == {}


def test_models_lista_los_alias(client):
    response = client.get("/v1/models", headers=HEADERS)
    assert response.status_code == 200
    data = response.json()
    assert data["object"] == "list"
    assert [m["id"] for m in data["data"]] == ["chat-default", "gemini", "ollama", "mock"]
    assert data["data"][0]["owned_by"] == "llm-gateway"


def test_rutas_v1_exigen_autenticacion():
    pool = FakePool(row=(TEAM_ID,))
    app.dependency_overrides[get_pool] = lambda: pool
    app.dependency_overrides[get_providers] = lambda: {"mock": MockProvider(0, 0.0)}
    try:
        client = TestClient(app)
        # Sin cabecera, require_team corta antes de tocar la base.
        assert client.get("/v1/models").status_code == 401
        assert client.post("/v1/chat/completions", json=body()).status_code == 401
        assert pool.executed == []
    finally:
        app.dependency_overrides.clear()


def test_sdk_openai_funciona_cambiando_solo_base_url(client):
    """El SDK real de OpenAI, sobre el TestClient: lo que verá cualquier aplicación."""
    sdk = openai.OpenAI(
        base_url="http://testserver/v1", api_key="sk-gw-prueba", http_client=client, max_retries=0
    )
    completion = sdk.chat.completions.create(
        model="mock", messages=[{"role": "user", "content": "¿Qué es Raft?"}], max_tokens=5
    )
    assert completion.choices[0].message.content == "simulada " * 4 + "simulada"
    assert completion.choices[0].finish_reason == "length"
    assert completion.usage.completion_tokens == 5
    assert [m.id for m in sdk.models.list()] == ["chat-default", "gemini", "ollama", "mock"]

    with pytest.raises(openai.NotFoundError) as info:
        sdk.chat.completions.create(model="no-existe", messages=[{"role": "user", "content": "x"}])
    assert info.value.code == "model_not_found"
