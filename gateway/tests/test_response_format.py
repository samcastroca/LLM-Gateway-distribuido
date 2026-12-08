"""Salida en JSON con response_format (#60): esquema, reenvío, mock y SDK de OpenAI."""

import asyncio
import json
import uuid
from enum import StrEnum

import httpx2
import openai
import pytest
from conftest import FakeLedger
from fastapi.testclient import TestClient
from pydantic import BaseModel

from app.auth import require_team
from app.cache import cache_key
from app.config import Settings, get_settings
from app.ledger import get_ledger
from app.main import app
from app.providers import ChatRequest, MockProvider, OpenAICompatibleProvider
from app.providers.json_ejemplo import ejemplo
from app.v1 import get_providers

TEAM_ID = uuid.UUID("11111111-2222-3333-4444-555555555555")
HEADERS = {"Authorization": "Bearer sk-gw-prueba"}
MESSAGES = [{"role": "user", "content": "Bogotá"}]


class Pais(StrEnum):
    colombia = "Colombia"
    peru = "Perú"


class Barrio(BaseModel):
    nombre: str
    habitantes: int


class Ciudad(BaseModel):
    nombre: str
    pais: Pais
    capital: bool
    altitud_m: float | None = None
    barrios: list[Barrio]


def schema_de(modelo) -> dict:
    return {
        "type": "json_schema",
        "json_schema": {"name": "x", "schema": modelo.model_json_schema()},
    }


class Spy(MockProvider):
    def __init__(self):
        super().__init__(0, 0.0)
        self.sent: list[ChatRequest] = []

    async def complete(self, request):
        self.sent.append(request)
        return await super().complete(request)


@pytest.fixture
def setup():
    spy, ledger = Spy(), FakeLedger()
    settings = Settings(db_password="x", gateway_instance="gateway-test")
    app.dependency_overrides[require_team] = lambda: TEAM_ID
    app.dependency_overrides[get_ledger] = lambda: ledger
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_providers] = lambda: {"mock": spy}
    yield TestClient(app), spy
    app.dependency_overrides.clear()


def post(client, **extra):
    body = {"model": "mock", "messages": MESSAGES, **extra}
    return client.post("/v1/chat/completions", json=body, headers=HEADERS)


# --- Esquema y reenvío ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("formato", "enviado"),
    [
        (None, None),
        ({"type": "text"}, None),  # el valor por defecto no se reenvía
        ({"type": "json_object"}, {"type": "json_object"}),
        (
            {"type": "json_schema", "json_schema": {"name": "c", "schema": {"type": "object"}}},
            {"type": "json_schema", "json_schema": {"name": "c", "schema": {"type": "object"}}},
        ),
    ],
)
def test_se_reenvia_al_proveedor_en_la_forma_de_openai(setup, formato, enviado):
    client, spy = setup
    response = post(client, **({"response_format": formato} if formato else {}))
    assert response.status_code == 200, response.text
    assert spy.sent[-1].response_format == enviado


@pytest.mark.parametrize(
    "formato",
    [
        {"type": "xml"},
        {"type": "json_schema"},  # sin json_schema
        {"type": "json_schema", "json_schema": {"name": "c"}},  # sin schema
        {"type": "json_schema", "json_schema": {"name": "", "schema": {}}},  # nombre vacío
        "json",
    ],
)
def test_mal_formado_400_con_param_response_format(setup, formato):
    client, spy = setup
    response = post(client, response_format=formato)
    assert response.status_code == 400
    error = response.json()["error"]
    assert error["type"] == "invalid_request_error"
    assert error["param"].startswith("response_format")
    assert not spy.sent


def test_tools_y_stream_siguen_rechazados(setup):
    client, _ = setup
    assert post(client, response_format={"type": "json_object"}, stream=True).status_code == 400
    tools = [{"type": "function", "function": {"name": "f", "parameters": {}}}]
    assert post(client, tools=tools).status_code == 400


def test_proveedor_compatible_envia_response_format():
    sent = {}

    def handler(request):
        sent["body"] = json.loads(request.content)
        return httpx2.Response(200, json={"choices": [{"message": {"content": "{}"}}]})

    provider = OpenAICompatibleProvider(
        "ollama",
        "http://ollama.test/v1",
        client=httpx2.AsyncClient(transport=httpx2.MockTransport(handler)),
        timeout=5.0,
        message_overhead=16,
    )
    formato = schema_de(Ciudad)
    asyncio.run(
        provider.complete(ChatRequest("llama3.2:1b", MESSAGES, 50, response_format=formato))
    )
    assert sent["body"]["response_format"] == formato


def test_la_cache_separa_formatos_distintos():
    args = (TEAM_ID, "mock", MESSAGES, 512, None, None, None)
    claves = {
        cache_key(*args),
        cache_key(*args, response_format={"type": "json_object"}),
        cache_key(*args, response_format=schema_de(Ciudad)),
    }
    assert len(claves) == 3


# --- Mock y JSON de ejemplo -----------------------------------------------------------------------


def test_el_ejemplo_cumple_el_modelo_de_pydantic():
    ciudad = Ciudad.model_validate(ejemplo(Ciudad.model_json_schema()))  # $defs, enum, anyOf
    assert ciudad.pais == Pais.colombia and ciudad.barrios == []


@pytest.mark.parametrize(
    ("schema", "esperado"),
    [
        ({"type": "array", "items": {"type": "integer"}, "minItems": 2}, [0, 0]),
        ({"const": "fijo"}, "fijo"),
        ({"type": ["null", "boolean"]}, False),
        ({"allOf": [{"properties": {"a": {}}}, {"properties": {"b": {"type": "number"}}}]}, None),
    ],
)
def test_ejemplos_de_esquemas(schema, esperado):
    valor = ejemplo(schema)
    if esperado is not None:
        assert valor == esperado
    else:
        assert set(valor) == {"a", "b"}


def test_mock_responde_json_valido_sin_pasar_el_limite(setup):
    client, _ = setup
    data = post(client, response_format=schema_de(Ciudad), max_tokens=500).json()
    Ciudad.model_validate_json(data["choices"][0]["message"]["content"])
    assert data["choices"][0]["finish_reason"] == "stop"
    assert json.loads(post(client, response_format={"type": "json_object"}).json()["choices"][0][
        "message"]["content"]) == {"respuesta": "simulada"}  # fmt: skip
    limitado = post(client, response_format=schema_de(Ciudad), max_tokens=3).json()
    assert limitado["usage"]["completion_tokens"] == 3  # el costo nunca supera lo reservado


def test_sdk_de_openai_parse_devuelve_el_objeto(setup):
    """Lo que hace LangChain con with_structured_output: el SDK pide json_schema y parsea."""
    client, spy = setup
    sdk = openai.OpenAI(
        base_url="http://testserver/v1", api_key="sk-gw-prueba", http_client=client, max_retries=0
    )
    completion = sdk.chat.completions.parse(model="mock", messages=MESSAGES, response_format=Ciudad)
    assert isinstance(completion.choices[0].message.parsed, Ciudad)
    assert spy.sent[-1].response_format["type"] == "json_schema"
