"""OpenAICompatibleProvider (Ollama y Gemini) contra respuestas HTTP simuladas."""

import asyncio
import json

import httpx2
import pytest

from app.billing import input_token_bound
from app.providers import ChatRequest, OpenAICompatibleProvider, ProviderError

KEY = "AIza-clave-secreta-de-prueba"
MESSAGES = [{"role": "user", "content": "¿Qué es Raft?"}]


def provider(handler, *, api_key=KEY, requires_key=True, timeout=5.0):
    client = httpx2.AsyncClient(transport=httpx2.MockTransport(handler))
    return OpenAICompatibleProvider(
        "gemini",
        "https://ejemplo.test/v1beta/openai/",
        client=client,
        timeout=timeout,
        message_overhead=16,
        tools_overhead=256,
        api_key=api_key,
        requires_key=requires_key,
    )


def ok(usage: dict | None = None, content="Raft es un algoritmo de consenso.", finish="stop"):
    body = {
        "choices": [{"message": {"role": "assistant", "content": content}, "finish_reason": finish}]
    }
    if usage is not None:
        body["usage"] = usage
    return httpx2.Response(200, json=body)


def complete(p, max_tokens=50):
    return asyncio.run(p.complete(ChatRequest("gemini-3.5-flash-lite", MESSAGES, max_tokens)))


def test_respuesta_valida_y_cuerpo_enviado():
    sent = {}

    def handler(request: httpx2.Request):
        sent["url"] = str(request.url)
        sent["auth"] = request.headers.get("authorization")
        sent["body"] = json.loads(request.content)
        return ok({"prompt_tokens": 8, "completion_tokens": 12, "total_tokens": 20})

    result = complete(provider(handler), max_tokens=50)
    assert (result.prompt_tokens, result.completion_tokens) == (8, 12)
    assert result.content == "Raft es un algoritmo de consenso."
    assert result.model == "gemini-3.5-flash-lite"
    assert sent["url"] == "https://ejemplo.test/v1beta/openai/chat/completions"
    assert sent["auth"] == f"Bearer {KEY}"
    # El límite de salida va siempre (regla de costo); los opcionales ausentes no se envían.
    assert sent["body"] == {
        "model": "gemini-3.5-flash-lite",
        "messages": MESSAGES,
        "max_tokens": 50,
    }


def test_razonamiento_fuera_de_completion_tokens_se_cobra():
    # Gemini: total_tokens incluye el razonamiento que completion_tokens no cuenta.
    usage = {"prompt_tokens": 8, "completion_tokens": 12, "total_tokens": 45}
    result = complete(provider(lambda r: ok(usage)))
    assert (result.prompt_tokens, result.completion_tokens) == (8, 37)


def test_sin_usage_se_cobra_la_cota_superior():
    result = complete(provider(lambda r: ok(None)), max_tokens=50)
    assert result.prompt_tokens == input_token_bound(MESSAGES, 16)
    assert result.completion_tokens == 50


def test_finish_reason_length():
    usage = {"prompt_tokens": 8, "completion_tokens": 50, "total_tokens": 58}
    assert complete(provider(lambda r: ok(usage, finish="length"))).finish_reason == "length"


@pytest.mark.parametrize(
    ("respuesta", "esperado"),
    [
        (
            httpx2.Response(
                400,
                json=[
                    {
                        "error": {
                            "code": 400,
                            "status": "INVALID_ARGUMENT",
                            "message": f"API key not valid: {KEY}",
                        }
                    }
                ],
            ),
            "HTTP 400 (INVALID_ARGUMENT)",
        ),
        (
            httpx2.Response(
                401, json={"error": {"code": "invalid_api_key", "message": f"bad key {KEY}"}}
            ),
            "HTTP 401 (invalid_api_key)",
        ),
        (httpx2.Response(500, text="Internal error"), "HTTP 500"),
        (httpx2.Response(200, text="no es json"), "formato inesperado"),
        (httpx2.Response(200, json={"choices": []}), "formato inesperado"),
    ],
    ids=["400-gemini", "401", "500", "json-roto", "sin-choices"],
)
def test_errores_del_proveedor_sin_filtrar_la_clave(respuesta, esperado):
    with pytest.raises(ProviderError) as info:
        complete(provider(lambda r: respuesta))
    assert esperado in str(info.value)
    assert KEY not in str(info.value)
    assert info.value.provider == "gemini"


def test_timeout_y_error_de_red():
    def lento(request):
        raise httpx2.ReadTimeout("timed out", request=request)

    def caido(request):
        raise httpx2.ConnectError(f"connect failed https://x?key={KEY}", request=request)

    with pytest.raises(ProviderError, match="sin respuesta en 5 s"):
        complete(provider(lento))
    with pytest.raises(ProviderError) as info:
        complete(provider(caido))
    assert "error de red (ConnectError)" in str(info.value)
    assert KEY not in str(info.value)


def test_sin_clave_falla_sin_llamar_a_la_red():
    llamadas = []

    def handler(request):
        llamadas.append(request)
        return ok({"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2})

    with pytest.raises(ProviderError, match="sin clave"):
        complete(provider(handler, api_key=""))
    assert llamadas == []


def test_ollama_no_necesita_clave_ni_envia_authorization():
    headers = {}

    def handler(request):
        headers.update(request.headers)
        return ok({"prompt_tokens": 3, "completion_tokens": 4, "total_tokens": 7})

    complete(provider(handler, api_key=None, requires_key=False))
    assert "authorization" not in headers
