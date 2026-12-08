"""Reintentos ante fallos de la base (docs/modelo-datos.md, «Errores que el gateway reintenta»).

Porta al gateway asíncrono la referencia de scripts/flujo.py: misma clasificación, mismo plazo y
misma espera. Agotado el plazo, el gateway falla cerrado con 503: nunca aprueba sin poder reservar
ni entrega una respuesta sin poder registrarla.
"""

import asyncio
import random
import time
from collections.abc import Awaitable, Callable
from typing import Literal

import psycopg
from psycopg_pool import PoolTimeout

from app.errors import database_unavailable

Kind = Literal["transient", "ambiguous", "connection", "other"]

# La sentencia no se aplicó: conflicto o deadlock que YSQL no resolvió con sus reintentos, o
# cancelada por statement_timeout.
TRANSIENT = {"40001", "40P01", "57014"}
# Se perdió la conexión o el servidor se apaga: si iba una escritura, no se sabe si hubo COMMIT.
CONNECTION_LOST = ("08", "57P01", "57P02", "57P03")
# Error interno de YugabyteDB (p. ej. RPC a un nodo apagado que vence): resultado incierto.
# Reintentarlo es seguro solo porque cada escritura del flujo es idempotente (ADR 0004).
INTERNAL = "XX000"

INITIAL_WAIT = 0.05
MAX_WAIT = 1.0


def classify(exc: BaseException) -> Kind:
    if isinstance(exc, (PoolTimeout, psycopg.errors.ConnectionTimeout, OSError)):
        return "connection"  # no se llegó a ejecutar nada
    sqlstate = getattr(exc, "sqlstate", None)
    if sqlstate in TRANSIENT:
        return "transient"
    if sqlstate == INTERNAL or (sqlstate and sqlstate.startswith(CONNECTION_LOST)):
        return "ambiguous"
    if isinstance(exc, psycopg.OperationalError) and sqlstate is None:
        return "ambiguous"  # el socket se cerró: server closed the connection unexpectedly
    return "other"  # error de programación o de datos (22xxx, 23xxx, 42xxx...): no se reintenta


async def with_retries[T](
    operation: Callable[[], Awaitable[T]],
    *,
    deadline: float,
    resolve: Callable[[], Awaitable[T | None]] | None = None,
) -> T:
    """Ejecuta `operation` y la repite ante errores reintentables durante `deadline` segundos.

    Desde el segundo intento, `resolve` (si existe) averigua si un intento anterior ya se
    confirmó (error ambiguo): si devuelve algo distinto de None, ese es el resultado.
    """
    limit = time.monotonic() + deadline
    wait = INITIAL_WAIT
    attempt = 0
    while True:
        attempt += 1
        try:
            if attempt > 1 and resolve is not None:
                resolved = await resolve()
                if resolved is not None:
                    return resolved
            return await operation()
        except Exception as exc:
            if classify(exc) == "other":
                raise
            pause = wait * random.uniform(0.5, 1.0)
            if time.monotonic() + pause >= limit:
                raise database_unavailable() from exc
            await asyncio.sleep(pause)
            wait = min(wait * 2, MAX_WAIT)
