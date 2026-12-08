"""Pasos 2 y 4 del flujo contra la base: reserva, cierre y liberación (docs/modelo-datos.md).

Cada método ejecuta las sentencias de db/queries/ con los parámetros del contrato. Un error de base
se convierte en 503 (fail closed): sin reintentos todavía, que llegan en #13 en este mismo lugar.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Annotated
from uuid import UUID

import psycopg
from fastapi import Depends
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool, PoolTimeout

from app.billing import Price
from app.db import get_pool
from app.errors import database_unavailable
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
    def __init__(self, pool: AsyncConnectionPool):
        self.pool = pool

    @asynccontextmanager
    async def _connection(self) -> AsyncIterator[psycopg.AsyncConnection]:
        try:
            async with self.pool.connection() as conn:
                yield conn
        except (psycopg.Error, PoolTimeout, OSError) as exc:
            raise database_unavailable() from exc

    async def price(self, provider: str, model: str) -> Price:
        async with self._connection() as conn:
            cursor = await conn.execute(SQL["model_price"], {"provider": provider, "model": model})
            row = await cursor.fetchone()
        if row is None:
            # Error de configuración: el alias apunta a un modelo sin precio en model_prices.
            raise RuntimeError(f"Sin precio para {provider}/{model} en model_prices")
        return Price(*row)

    async def reserve(self, r: Reservation, latency_ms: int) -> bool:
        """True si quedó reservada; False si el presupuesto no alcanza (queda rejected_budget)."""
        async with self._connection() as conn:
            if await (await conn.execute(SQL["reserve"], r.params())).fetchone():
                return True
            # 0 filas: quizá el mes aún no está abierto. Se abre y se reintenta una vez.
            await conn.execute(SQL["open_period"], r.params())
            if await (await conn.execute(SQL["reserve"], r.params())).fetchone():
                return True
            await conn.execute(SQL["reject"], r.params(latency_ms=latency_ms))
            return False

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
        async with self._connection() as conn, conn.transaction():
            if await (await conn.execute(SQL["settle"], params)).fetchone() is None:
                # 0 filas: la petición ya estaba cerrada (contrato, «Reintentos»).
                raise psycopg.Rollback()
            await conn.execute(SQL["settle_payload"], params)

    async def release(self, r: Reservation, *, attempts: int, latency_ms: int, error: str) -> None:
        """Devuelve la reserva y deja el log en provider_error."""
        params = r.params(attempts=attempts, latency_ms=latency_ms, error=error)
        async with self._connection() as conn:
            await conn.execute(SQL["release"], params)


def get_ledger(pool: Annotated[AsyncConnectionPool, Depends(get_pool)]) -> Ledger:
    return Ledger(pool)
