"""Pasos 2 y 4 del flujo contra la base: reserva, cierre y liberación (docs/modelo-datos.md).

Cada método ejecuta las sentencias de db/queries/ con los parámetros del contrato, como una unidad
completa que se reintenta ante fallos de la base (app/retry.py). Las reglas de idempotencia son las
de «Reintentos e idempotencia»: reintentar nunca cobra dos veces ni duplica un registro.
"""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Annotated
from uuid import UUID

import psycopg
from fastapi import Depends
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from app.billing import Price
from app.config import Settings, get_settings
from app.db import get_pool
from app.retry import with_retries
from app.sql import SQL


@dataclass(frozen=True)
class Reservation:
    """Lo que identifica una petición en la base; los nombres son los parámetros del contrato."""

    request_id: UUID
    team_id: UUID
    period: date
    model_alias: str
    estimated_cost: Decimal

    def params(self, **extra) -> dict:
        return {
            "request_id": self.request_id,
            "team_id": self.team_id,
            "period": self.period,
            "model_alias": self.model_alias,
            "estimated_cost": self.estimated_cost,
            **extra,
        }


class Ledger:
    def __init__(self, pool: AsyncConnectionPool, deadline: float):
        self.pool = pool
        self.deadline = deadline  # plazo total de reintentos de cada paso (DB_RETRY_DEADLINE)

    async def price(self, provider: str, model: str) -> Price:
        async def operation():
            async with self.pool.connection() as conn:
                params = {"provider": provider, "model": model}
                return await (await conn.execute(SQL["model_price"], params)).fetchone()

        row = await with_retries(operation, deadline=self.deadline)
        if row is None:
            # Error de configuración: el alias apunta a un modelo sin precio en model_prices.
            raise RuntimeError(f"Sin precio para {provider}/{model} en model_prices")
        return Price(*row)

    async def _status(self, request_id) -> str | None:
        async with self.pool.connection() as conn:
            row = await (
                await conn.execute(SQL["find_request"], {"request_id": request_id})
            ).fetchone()
        return row[0] if row else None

    async def reserve(self, r: Reservation, latency_ms: int) -> bool:
        """True si quedó reservada; False si el presupuesto no alcanza (queda rejected_budget)."""

        async def resolve() -> bool | None:
            # Tras un error ambiguo: ¿se confirmó un intento anterior? Sin fila, se repite.
            status = await self._status(r.request_id)
            return None if status is None else status != "rejected_budget"

        async def operation() -> bool:
            async with self.pool.connection() as conn:
                try:
                    if await (await conn.execute(SQL["reserve"], r.params())).fetchone():
                        return True
                    # 0 filas: quizá el mes aún no está abierto. Se abre y se reintenta una vez.
                    await conn.execute(SQL["open_period"], r.params())
                    if await (await conn.execute(SQL["reserve"], r.params())).fetchone():
                        return True
                    await conn.execute(SQL["reject"], r.params(latency_ms=latency_ms))
                    return False
                except psycopg.errors.UniqueViolation:
                    # 23505 en request_logs_pkey: un intento anterior ya se confirmó (contrato).
                    pass
            result = await resolve()
            if result is None:
                raise RuntimeError("23505 sin fila en request_logs")  # no debería ocurrir
            return result

        return await with_retries(operation, deadline=self.deadline, resolve=resolve)

    async def settle(
        self,
        r: Reservation,
        *,
        provider: str,
        model: str,
        prompt_tokens: int,
        completion_tokens: int,
        cost: Decimal,
        attempts: int,
        latency_ms: int,
        messages: list[dict[str, str]],
        response: str,
    ) -> None:
        """Cierre en UNA transacción: log a success, ajuste de spent y payload."""
        params = r.params(
            provider=provider,
            model=model,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            cost=cost,
            attempts=attempts,
            latency_ms=latency_ms,
            messages=Jsonb(messages),
            response=response,
        )

        async def operation() -> None:
            async with self.pool.connection() as conn, conn.transaction():
                if await (await conn.execute(SQL["settle"], params)).fetchone() is None:
                    # 0 filas: el cierre ya estaba confirmado (p. ej. por un intento anterior
                    # cuyo COMMIT no llegó a confirmarse al cliente). No se duplica nada.
                    raise psycopg.Rollback()
                await conn.execute(SQL["settle_payload"], params)

        # Tras un error ambiguo no hace falta consultar antes: si el cierre anterior se confirmó,
        # settle.sql devuelve 0 filas y el reintento termina sin cambios.
        await with_retries(operation, deadline=self.deadline)

    async def release(self, r: Reservation, *, attempts: int, latency_ms: int, error: str) -> None:
        """Devuelve la reserva y deja el log en provider_error. 0 filas: ya estaba liberada."""
        params = r.params(attempts=attempts, latency_ms=latency_ms, error=error)

        async def operation() -> None:
            async with self.pool.connection() as conn:
                await conn.execute(SQL["release"], params)

        await with_retries(operation, deadline=self.deadline)


def get_ledger(
    pool: Annotated[AsyncConnectionPool, Depends(get_pool)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> Ledger:
    return Ledger(pool, settings.db_retry_deadline)
