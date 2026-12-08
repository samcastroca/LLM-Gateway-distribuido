import asyncio
import time

import psycopg
import pytest
from psycopg import errors
from psycopg_pool import PoolTimeout

from app.errors import APIError
from app.retry import classify, with_retries


@pytest.mark.parametrize(
    ("exc", "kind"),
    [
        (errors.SerializationFailure("could not serialize access"), "transient"),  # 40001
        (errors.DeadlockDetected("deadlock detected"), "transient"),  # 40P01
        (errors.QueryCanceled("statement timeout"), "transient"),  # 57014
        (errors.InternalError_("GetTransactionStatus RPC timed out"), "ambiguous"),  # XX000
        (errors.ConnectionFailure("connection failure"), "ambiguous"),  # 08006
        (errors.AdminShutdown("terminating connection"), "ambiguous"),  # 57P01
        (psycopg.OperationalError("server closed the connection unexpectedly"), "ambiguous"),
        (errors.ConnectionTimeout("connection timeout expired"), "connection"),
        (PoolTimeout("couldn't get a connection"), "connection"),
        (ConnectionRefusedError(), "connection"),
        (errors.UniqueViolation("duplicate key"), "other"),  # 23505
        (errors.SyntaxError("syntax error"), "other"),  # 42601
        (errors.NumericValueOutOfRange("out of range"), "other"),  # 22003
        (ValueError("bug"), "other"),
    ],
)
def test_classify_sigue_la_tabla_del_contrato(exc, kind):
    assert classify(exc) == kind


def failing(*errors_to_raise, result="ok"):
    """Operación que lanza estos errores en orden y después devuelve `result`."""
    pending = list(errors_to_raise)
    calls = []

    async def operation():
        calls.append(time.monotonic())
        if pending:
            raise pending.pop(0)
        return result

    return operation, calls


def test_transitorio_y_despues_exito():
    operation, calls = failing(errors.SerializationFailure("40001"), errors.InternalError_("XX000"))
    assert asyncio.run(with_retries(operation, deadline=5)) == "ok"
    assert len(calls) == 3


def test_errores_persistentes_503_dentro_del_plazo():
    async def always_down():
        raise psycopg.OperationalError("server closed the connection unexpectedly")

    inicio = time.monotonic()
    with pytest.raises(APIError) as info:
        asyncio.run(with_retries(always_down, deadline=0.3))
    assert time.monotonic() - inicio < 0.6
    assert (info.value.status, info.value.code) == (503, "database_unavailable")
    assert info.value.headers == {"x-should-retry": "true", "Retry-After": "2"}


def test_error_de_programacion_no_se_reintenta():
    operation, calls = failing(errors.SyntaxError("42601"))
    with pytest.raises(errors.SyntaxError):
        asyncio.run(with_retries(operation, deadline=5))
    assert len(calls) == 1


def test_espera_creciente_entre_intentos():
    operation, calls = failing(*[errors.SerializationFailure("40001")] * 4)
    asyncio.run(with_retries(operation, deadline=5))
    pausas = [b - a for a, b in zip(calls, calls[1:], strict=False)]
    assert pausas[-1] > pausas[0]  # 50 ms, 100 ms, 200 ms, 400 ms (con jitter de ×0.5 a ×1)


def test_resolve_gana_tras_un_error_ambiguo():
    """Un COMMIT que se confirmó pero cuya respuesta se perdió: no se repite la escritura."""
    operation, calls = failing(psycopg.OperationalError("consuming input failed"))

    async def resolve():
        return "ya confirmada"

    assert asyncio.run(with_retries(operation, deadline=5, resolve=resolve)) == "ya confirmada"
    assert len(calls) == 1  # la operación no se volvió a ejecutar


def test_resolve_sin_respuesta_repite_la_operacion():
    operation, calls = failing(psycopg.OperationalError("consuming input failed"))

    async def resolve():
        return None  # el intento anterior no se confirmó

    assert asyncio.run(with_retries(operation, deadline=5, resolve=resolve)) == "ok"
    assert len(calls) == 2
