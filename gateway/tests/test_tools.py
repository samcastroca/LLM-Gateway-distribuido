"""Herramientas (#62): esquema, costo, reenvío, mock, registro y un agente con el SDK de OpenAI."""

import asyncio
import json
import uuid

import httpx2
import openai
import pytest
from conftest import FakeLedger
from fastapi.testclient import TestClient

from app.auth import require_team
from app.billing import input_token_bound
from app.config import Settings, get_settings
from app.ledger import get_ledger
from app.main import app
from app.providers import ChatRequest, MockProvider, OpenAICompatibleProvider
from app.providers.mock import count_prompt_tokens
from app.v1 import get_providers

TEAM_ID = uuid.UUID("11111111-2222-3333-4444-555555555555")
HEADERS = {"Authorization": "Bearer sk-gw-prueba"}
CLIMA = {
    "type": "function",
    "function": {
        "name": "clima",
        "description": "Clima actual de una ciudad.",
        "parameters": {
            "type": "object",
            "properties": {
                "ciudad": {"type": "string"},
                "unidad": {"type": "string", "enum": ["c", "f"]},
            },
            "required": ["ciudad"],
        },
    },
}
HORA = {"type": "function", "function": {"name": "hora", "parameters": {"type": "object"}}}
PREGUNTA = [{"role": "user", "content": "¿Qué clima hace en Bogotá?"}]
LLAMADA = {
    "id": "call_1",
    "type": "function",
    "function": {"name": "clima", "arguments": '{"ciudad": "Bogotá"}'},
}
CON_RESULTADO = [
    *PREGUNTA,
    {"role": "assistant", "content": None, "tool_calls": [LLAMADA]},
    {"role": "tool", "tool_call_id": "call_1", "content": "14 °C, nublado"},
]


class Spy(MockProvider):
    def __init__(self):
        super().__init__(0, 0.0)
        self.sent: list[ChatRequest] = []

    async def complete(self, request):
        self.sent.append(request)
        return await super().complete(request)


@pytest.fixture
def setup():
    def make(cache_ttl_s: int = 0):
        spy, ledger = Spy(), FakeLedger()
        settings = Settings(db_password="x", gateway_instance="gw-test", cache_ttl_s=cache_ttl_s)
        app.dependency_overrides[require_team] = lambda: TEAM_ID
        app.dependency_overrides[get_ledger] = lambda: ledger
        app.dependency_overrides[get_settings] = lambda: settings
        app.dependency_overrides[get_providers] = lambda: {"mock": spy}
        return TestClient(app), spy, ledger

    yield make
    app.dependency_overrides.clear()


def post(client, messages=PREGUNTA, **extra):
    body = {"model": "mock", "messages": messages, **extra}
    return client.post("/v1/chat/completions", json=body, headers=HEADERS)


# --- Flujo con el mock ----------------------------------------------------------------------------


def test_primero_pide_la_herramienta_y_con_el_resultado_responde(setup):
    client, spy, ledger = setup()
    primera = post(client, tools=[CLIMA]).json()
    choice = primera["choices"][0]
    assert choice["finish_reason"] == "tool_calls"
    assert choice["message"]["content"] is None
    (llamada,) = choice["message"]["tool_calls"]
    assert llamada["function"]["name"] == "clima"
    assert json.loads(llamada["function"]["arguments"]) == {"ciudad": "simulada", "unidad": "c"}

    segunda = post(client, CON_RESULTADO, tools=[CLIMA]).json()["choices"][0]
    assert segunda["finish_reason"] in ("stop", "length")
    assert segunda["message"]["content"].startswith("simulada")
    assert "tool_calls" not in segunda["message"]
    # Lo reenviado: las herramientas y los mensajes con la llamada y el resultado.
    assert spy.sent[-1].tools == [CLIMA]
    assert spy.sent[-1].messages[1] == {"role": "assistant", "tool_calls": [LLAMADA]}
    assert spy.sent[-1].messages[2]["tool_call_id"] == "call_1"


def test_tool_choice(setup):
    client, spy, _ = setup()
    nombrada = {"type": "function", "function": {"name": "hora"}}
    r = post(client, tools=[CLIMA, HORA], tool_choice=nombrada, parallel_tool_calls=False).json()
    assert r["choices"][0]["message"]["tool_calls"][0]["function"]["name"] == "hora"
    assert spy.sent[-1].tool_choice == nombrada and spy.sent[-1].parallel_tool_calls is False
    sin = post(client, tools=[CLIMA], tool_choice="none").json()["choices"][0]
    assert sin["finish_reason"] != "tool_calls"


def test_se_registra_el_json_de_las_llamadas_y_cobra_dentro_de_lo_reservado(setup):
    client, _, ledger = setup()
    response = post(client, tools=[CLIMA])
    cierre = ledger.closed[uuid.UUID(response.headers["X-Request-Id"])]
    guardado = json.loads(cierre["response"])
    assert guardado["content"] is None and guardado["tool_calls"][0]["function"]["name"] == "clima"
    assert cierre["messages"] == PREGUNTA
    assert ledger.spent <= ledger.budget  # FakeLedger: spent = costo real tras el cierre


def test_con_herramientas_no_se_usa_la_cache(setup):
    client, spy, _ = setup(cache_ttl_s=300)
    for _ in range(2):
        response = post(client, tools=[CLIMA])
        assert "X-Gateway-Cache" not in response.headers
    assert len(spy.sent) == 2


# --- Validación -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("extra", "param"),
    [
        ({"messages": [{"role": "tool", "content": "x"}]}, "messages.0"),  # sin tool_call_id
        ({"messages": [{"role": "user", "content": "x", "tool_calls": [LLAMADA]}]}, "messages.0"),
        ({"messages": [{"role": "assistant", "content": None}]}, "messages.0"),
        ({"tools": [{"type": "function", "function": {"name": "con espacios"}}]}, "tools.0"),
        ({"tools": [{"type": "retrieval"}]}, "tools.0.type"),
        ({"tools": []}, "tools"),
        ({"tools": [CLIMA], "tool_choice": "siempre"}, "tool_choice"),
        (
            {"tools": [CLIMA], "tool_choice": {"type": "function", "function": {"name": "otra"}}},
            "tool_choice",
        ),
        ({"functions": [{"name": "f"}]}, "functions"),  # la forma antigua sigue rechazada
    ],
)
def test_mal_formado_400_con_su_param(setup, extra, param):
    client, spy, _ = setup()
    response = post(client, **({"messages": PREGUNTA} | extra))
    assert response.status_code == 400, response.text
    assert response.json()["error"]["param"].startswith(param)
    assert not spy.sent


# --- Regla de costo -------------------------------------------------------------------------------


def test_la_cota_de_entrada_cuenta_herramientas_llamadas_y_plantilla():
    sin = input_token_bound(PREGUNTA, 16)
    con = input_token_bound(PREGUNTA, 16, [CLIMA], 256)
    tools_bytes = len(json.dumps([CLIMA], ensure_ascii=False, separators=(",", ":")).encode())
    assert con - sin == tools_bytes + 256
    assert input_token_bound(CON_RESULTADO, 16) > input_token_bound(PREGUNTA, 16) + 2 * 16


def test_el_mock_nunca_supera_la_cota():
    request = ChatRequest("mock-1", CON_RESULTADO, 50, tools=[CLIMA, HORA])
    assert count_prompt_tokens(request) <= input_token_bound(CON_RESULTADO, 16, [CLIMA, HORA], 0)


# --- Proveedor compatible con OpenAI --------------------------------------------------------------


def provider(handler):
    return OpenAICompatibleProvider(
        "gemini",
        "https://ejemplo.test/v1beta/openai/",
        client=httpx2.AsyncClient(transport=httpx2.MockTransport(handler)),
        timeout=5.0,
        message_overhead=16,
        tools_overhead=256,
        api_key="k",
        requires_key=True,
    )


def test_proveedor_reenvia_y_normaliza_las_llamadas():
    sent = {}

    def handler(request):
        sent["body"] = json.loads(request.content)
        message = {
            "role": "assistant",
            "content": None,
            # Sin id y con los argumentos como objeto: se normalizan.
            "tool_calls": [
                {"type": "function", "function": {"name": "clima", "arguments": {"ciudad": "Lima"}}}
            ],
        }
        return httpx2.Response(
            200, json={"choices": [{"message": message, "finish_reason": "stop"}]}
        )

    request = ChatRequest("gemini-x", CON_RESULTADO, 50, tools=[CLIMA], tool_choice="required")
    result = asyncio.run(provider(handler).complete(request))
    assert sent["body"]["tools"] == [CLIMA] and sent["body"]["tool_choice"] == "required"
    assert sent["body"]["messages"] == CON_RESULTADO
    assert "parallel_tool_calls" not in sent["body"]
    assert result.finish_reason == "tool_calls" and result.content == ""
    (llamada,) = result.tool_calls
    assert llamada["id"].startswith("call_")
    assert json.loads(llamada["function"]["arguments"]) == {"ciudad": "Lima"}
    # Sin usage se cobra la cota, que ahora incluye las herramientas.
    assert result.prompt_tokens == input_token_bound(CON_RESULTADO, 16, [CLIMA], 256)


# --- Un agente con el SDK de OpenAI ---------------------------------------------------------------


def test_agente_completo_con_el_sdk(setup):
    """El ciclo de un agente de LangChain: pedir herramienta, ejecutarla, responder."""
    client, _, _ = setup()
    sdk = openai.OpenAI(
        base_url="http://testserver/v1", api_key="sk-gw-prueba", http_client=client, max_retries=0
    )
    messages: list = list(PREGUNTA)
    primera = sdk.chat.completions.create(model="mock", messages=messages, tools=[CLIMA])
    llamada = primera.choices[0].message.tool_calls[0]
    messages += [
        primera.choices[0].message.model_dump(exclude_none=True),
        {"role": "tool", "tool_call_id": llamada.id, "content": "14 °C"},
    ]
    final = sdk.chat.completions.create(model="mock", messages=messages, tools=[CLIMA])
    assert final.choices[0].message.content and not final.choices[0].message.tool_calls


def test_firma_de_gemini_se_conserva_y_se_completa_si_falta():
    firma = {"google": {"thought_signature": "EvAC-firma"}}
    sent = {}

    def handler(request):
        sent["body"] = json.loads(request.content)
        message = {
            "content": None,
            "tool_calls": [
                {
                    "id": "c9",
                    "type": "function",
                    "function": {"name": "clima", "arguments": "{}"},
                    "extra_content": firma,
                }
            ],
        }
        return httpx2.Response(200, json={"choices": [{"message": message}]})

    gemini = provider(handler)
    gemini.signs_tool_calls = True
    con_firma = {**LLAMADA, "id": "c2", "extra_content": firma}
    mensajes = [
        *PREGUNTA,
        {"role": "assistant", "tool_calls": [LLAMADA, con_firma]},  # LangChain perdió la 1.ª
        {"role": "tool", "tool_call_id": "call_1", "content": "14 °C"},
    ]
    result = asyncio.run(gemini.complete(ChatRequest("gemini-x", mensajes, 50, tools=[CLIMA])))
    enviadas = sent["body"]["messages"][1]["tool_calls"]
    assert (
        enviadas[0]["extra_content"]["google"]["thought_signature"]
        == "skip_thought_signature_validator"
    )
    assert enviadas[1]["extra_content"] == firma  # la que llegó, intacta
    assert "extra_content" not in mensajes[1]["tool_calls"][0]  # no se modifica la petición
    assert result.tool_calls[0]["extra_content"] == firma  # y vuelve al cliente


def test_ollama_no_recibe_firmas():
    sent = {}

    def handler(request):
        sent["body"] = json.loads(request.content)
        return httpx2.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    asyncio.run(provider(handler).complete(ChatRequest("x", CON_RESULTADO, 50, tools=[CLIMA])))
    assert "extra_content" not in sent["body"]["messages"][1]["tool_calls"][0]
