"""Flujo completo del endpoint contra YugabyteDB real (issue #12).

Se omiten si no hay GATEWAY_TEST_DB_PORT. Cada test usa una base propia, con el esquema y el seed
de db/, y la borra al terminar: nunca toca la base del sistema. Con el nodo de desarrollo:

    docker compose --profile dev up -d --wait yb-dev
    GATEWAY_TEST_DB_PORT=5434 uv run pytest tests/test_flujo_db.py
"""

import asyncio
import os
import secrets
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import psycopg
import pytest
from fastapi.testclient import TestClient

from app.auth import hash_api_key
from app.config import get_settings
from app.db import create_pool
from app.ledger import Ledger, Reservation
from app.main import app
from app.providers import MockProvider
from app.v1 import get_providers

PORT = os.environ.get("GATEWAY_TEST_DB_PORT")
HOST = os.environ.get("GATEWAY_TEST_DB_HOST", "127.0.0.1")
DB = Path(__file__).resolve().parents[2] / "db"
TEAM = "herramientas-internas"  # el equipo de US$1 del seed

pytestmark = pytest.mark.skipif(not PORT, reason="sin GATEWAY_TEST_DB_PORT: no hay base")


def connect(dbname: str) -> psycopg.Connection:
    return psycopg.connect(
        host=HOST,
        port=int(PORT),
        dbname=dbname,
        user=os.environ.get("DB_USER", "yugabyte"),
        password=os.environ.get("DB_PASSWORD_PRUEBAS", "yugabyte"),
        autocommit=True,
    )


class Base:
    """Una base de prueba con esquema, seed y una API key de herramientas-internas."""

    def __init__(self, name: str):
        self.name = name
        self.key = "sk-gw-test-" + secrets.token_urlsafe(16)
        with connect(name) as conn:
            for archivo in ("schema.sql", "seed.sql"):
                conn.execute((DB / archivo).read_text(encoding="utf-8"))
            self.team_id = conn.execute(
                "SELECT team_id FROM teams WHERE name = %s", (TEAM,)
            ).fetchone()[0]
            conn.execute(
                "INSERT INTO api_keys (key_hash, team_id, key_prefix) VALUES (%s, %s, %s)",
                (hash_api_key(self.key), self.team_id, self.key[:14]),
            )

    def one(self, sql: str, *params):
        with connect(self.name) as conn:
            return conn.execute(sql, params).fetchone()

    def spent(self) -> Decimal:
        return self.one(
            "SELECT spent FROM team_usage WHERE team_id = %s "
            "AND period = date_trunc('month', now() AT TIME ZONE 'UTC')::date",
            self.team_id,
        )[0]


@pytest.fixture
def base(monkeypatch):
    name = f"gw_test_{uuid.uuid4().hex[:10]}"
    with connect("yugabyte") as admin:
        admin.execute(f"CREATE DATABASE {name}")
    try:
        monkeypatch.setenv("DB_HOST", HOST)
        monkeypatch.setenv("DB_PORT", PORT)
        monkeypatch.setenv("DB_NAME", name)
        monkeypatch.setenv("MOCK_LATENCY_MS", "0")
        get_settings.cache_clear()
        yield Base(name)
    finally:
        get_settings.cache_clear()
        app.dependency_overrides.clear()
        with connect("yugabyte") as admin:
            admin.execute(f"DROP DATABASE IF EXISTS {name}")


def post(base: Base, failing: bool = False, **extra):
    if failing:
        app.dependency_overrides[get_providers] = lambda: {"mock": MockProvider(0, 1.0)}
    # psycopg asíncrono necesita un SelectorEventLoop (el de Windows por defecto no sirve).
    options = {"loop_factory": asyncio.SelectorEventLoop}
    with TestClient(app, backend_options=options) as client:  # corre el lifespan: pool real
        return client.post(
            "/v1/chat/completions",
            json={"model": "mock", "messages": [{"role": "user", "content": "Hola"}], **extra},
            headers={"Authorization": f"Bearer {base.key}"},
        )


def test_exito_cobra_exacto_y_registra_log_y_payload(base):
    antes = base.spent()
    response = post(base)
    assert response.status_code == 200, response.text
    request_id = response.headers["X-Request-Id"]
    assert response.json()["id"] == f"chatcmpl-{request_id}"

    status, cost, estimated, alias, model = base.one(
        "SELECT status, cost, estimated_cost, model_alias, model FROM request_logs "
        "WHERE request_id = %s",
        request_id,
    )
    usage = response.json()["usage"]
    esperado = (Decimal(usage["prompt_tokens"]) + 10 * usage["completion_tokens"]) / 1_000_000
    assert (status, alias, model) == ("success", "mock", "mock-1")
    assert cost == esperado <= estimated
    assert base.spent() - antes == esperado  # exactamente el costo real, sin redondeo

    messages, texto = base.one(
        "SELECT messages, response FROM request_payloads WHERE request_id = %s", request_id
    )
    assert messages == [{"role": "user", "content": "Hola"}]
    assert texto == response.json()["choices"][0]["message"]["content"]


def test_sin_saldo_429_y_spent_no_cambia(base):
    base.one(
        "UPDATE team_usage SET budget = 0.000001 WHERE team_id = %s RETURNING budget",
        base.team_id,
    )
    antes = base.spent()
    response = post(base)
    assert response.status_code == 429
    assert response.json()["error"]["code"] == "budget_exceeded"
    assert base.spent() == antes
    status, cost = base.one(
        "SELECT status, cost FROM request_logs WHERE request_id = %s",
        response.headers["X-Request-Id"],
    )
    assert (status, cost) == ("rejected_budget", 0)


def test_proveedor_falla_502_libera_la_reserva(base):
    antes = base.spent()
    response = post(base, failing=True)
    assert response.status_code == 502
    assert base.spent() == antes
    request_id = response.headers["X-Request-Id"]
    status, error = base.one(
        "SELECT status, error FROM request_logs WHERE request_id = %s", request_id
    )
    assert status == "provider_error"
    assert "fallo simulado" in error
    assert base.one("SELECT count(*) FROM request_payloads WHERE request_id = %s", request_id) == (
        0,
    )


def test_mes_sin_abrir_se_abre_y_reserva(base):
    base.one("DELETE FROM team_usage WHERE team_id = %s RETURNING team_id", base.team_id)
    response = post(base)
    assert response.status_code == 200, response.text
    assert base.spent() > 0


# --- Idempotencia (#13): repetir un paso, como hace un reintento, nunca cobra dos veces ---------


def run_with_ledger(steps):
    """Ejecuta `steps(ledger)` con un Ledger y un pool reales sobre la base de prueba."""

    async def main():
        pool = create_pool(get_settings())
        await pool.open(wait=True, timeout=10)
        try:
            return await steps(Ledger(pool, deadline=5))
        finally:
            await pool.close()

    return asyncio.run(main(), loop_factory=asyncio.SelectorEventLoop)


def reservation(base: Base, estimated: str = "0.005") -> Reservation:
    return Reservation(
        request_id=uuid.uuid4(),
        team_id=base.team_id,
        period=datetime.now(UTC).date().replace(day=1),
        model_alias="mock",
        estimated_cost=Decimal(estimated),
    )


def settle_kwargs() -> dict:
    return dict(
        provider="mock",
        model="mock-1",
        prompt_tokens=5,
        completion_tokens=50,
        cost=Decimal("0.000505"),
        attempts=1,
        latency_ms=200,
        messages=[{"role": "user", "content": "Hola"}],
        response="simulada",
    )


def test_reservar_dos_veces_cobra_una(base):
    antes = base.spent()
    r = reservation(base)

    async def steps(ledger):
        return await ledger.reserve(r, 1), await ledger.reserve(r, 1)

    assert run_with_ledger(steps) == (True, True)  # el segundo choca con 23505 y se resuelve
    assert base.spent() - antes == Decimal("0.005")


def test_cerrar_dos_veces_no_duplica_filas(base):
    antes = base.spent()
    r = reservation(base)

    async def steps(ledger):
        await ledger.reserve(r, 1)
        await ledger.settle(r, **settle_kwargs())
        await ledger.settle(r, **settle_kwargs())  # 0 filas en settle.sql: ya estaba cerrada

    run_with_ledger(steps)
    assert base.one(
        "SELECT count(*), min(status) FROM request_logs WHERE request_id = %s", r.request_id
    ) == (1, "success")
    assert base.one(
        "SELECT count(*) FROM request_payloads WHERE request_id = %s", r.request_id
    ) == (1,)
    assert base.spent() - antes == Decimal("0.000505")  # ajustado una sola vez


def test_liberar_dos_veces_descuenta_una(base):
    antes = base.spent()
    r = reservation(base)

    async def steps(ledger):
        await ledger.reserve(r, 1)
        await ledger.release(r, attempts=1, latency_ms=5, error="simulado")
        await ledger.release(r, attempts=1, latency_ms=5, error="simulado")

    run_with_ledger(steps)
    assert base.spent() == antes
    assert base.one("SELECT status FROM request_logs WHERE request_id = %s", r.request_id) == (
        "provider_error",
    )


# --- Cadena de conmutación (#16) -------------------------------------------------------------


def test_chat_default_conmuta_hasta_el_mock(base, monkeypatch):
    """Gemini sin clave y Ollama inalcanzable: responde el tercer eslabón y el log lo refleja."""
    monkeypatch.setenv("GEMINI_API_KEY", "")
    monkeypatch.setenv("OLLAMA_BASE_URL", "http://127.0.0.1:9/v1")  # puerto sin servicio
    get_settings.cache_clear()
    antes = base.spent()
    response = post(base, model="chat-default")
    assert response.status_code == 200, response.text
    assert response.json()["model"] == "mock-1"
    provider, attempts, alias, cost = base.one(
        "SELECT provider, attempts, model_alias, cost FROM request_logs WHERE request_id = %s",
        response.headers["X-Request-Id"],
    )
    assert (provider, attempts, alias) == ("mock", 3, "chat-default")
    assert base.spent() - antes == cost  # se cobró con el precio del mock, que respondió


def test_cache_la_segunda_no_llama_al_proveedor_ni_cobra(base, monkeypatch):
    # El mock tarda 300 ms: un acierto debe responder sin esperarlo (#24).
    monkeypatch.setenv("CACHE_TTL_S", "300")
    monkeypatch.setenv("MOCK_LATENCY_MS", "300")
    get_settings.cache_clear()
    antes = base.spent()
    primera, segunda = post(base), post(base)
    assert (primera.status_code, segunda.status_code) == (200, 200), segunda.text
    assert (primera.headers["X-Gateway-Cache"], segunda.headers["X-Gateway-Cache"]) == (
        "miss",
        "hit",
    )
    assert segunda.json()["choices"] == primera.json()["choices"]

    filas = {
        request_id: base.one(
            "SELECT status, provider, model, cost, attempts, latency_ms FROM request_logs "
            "WHERE request_id = %s",
            request_id,
        )
        for request_id in (primera.headers["X-Request-Id"], segunda.headers["X-Request-Id"])
    }
    status1, provider1, _, cost1, attempts1, latencia1 = filas[primera.headers["X-Request-Id"]]
    status2, provider2, model2, cost2, attempts2, latencia2 = filas[segunda.headers["X-Request-Id"]]
    assert (status1, provider1, attempts1) == ("success", "mock", 1)
    assert (status2, provider2, model2, cost2, attempts2) == ("success", "cache", "mock-1", 0, 0)
    assert latencia1 >= 300 > latencia2
    assert base.spent() - antes == cost1  # el acierto no cobró nada
    assert base.one(
        "SELECT count(*) FROM request_payloads WHERE request_id = %s",
        segunda.headers["X-Request-Id"],
    ) == (1,)
