import asyncio
import os
from contextlib import asynccontextmanager

# El middleware de app.errors lee get_settings(), que exige DB_PASSWORD.
os.environ.setdefault("DB_PASSWORD", "test")


class FakeCursor:
    def __init__(self, row):
        self.row = row

    async def fetchone(self):
        return self.row


class FakeConnection:
    def __init__(self, pool: "FakePool"):
        self.pool = pool

    async def execute(self, query: str, params: dict | None = None) -> FakeCursor:
        self.pool.executed.append((query, params))
        await asyncio.sleep(self.pool.delay)
        if self.pool.error:
            raise self.pool.error
        return FakeCursor(self.pool.row)


class FakePool:
    """Imita AsyncConnectionPool sin tocar una base real.

    `row` es lo que devuelve fetchone(); `error` se lanza al ejecutar; `executed` guarda las
    consultas con sus parámetros para poder revisarlas."""

    def __init__(self, delay: float = 0.0, error: Exception | None = None, row=None):
        self.delay = delay
        self.error = error
        self.row = row
        self.executed: list[tuple[str, dict | None]] = []

    @asynccontextmanager
    async def connection(self, timeout: float | None = None):
        yield FakeConnection(self)


class FakeLedger:
    """Ledger en memoria para los tests del endpoint sin base de datos.

    Un solo equipo con `budget`; las reservas abiertas suman a `spent` como en la base."""

    def __init__(self, budget: str = "1", price=None, prices: dict | None = None):
        from decimal import Decimal

        from app.billing import Price

        self.budget = Decimal(budget)
        self.spent = Decimal(0)
        self.price_value = price or Price(Decimal("1"), Decimal("10"))  # mock-1 del seed
        self.prices = prices or {}  # (proveedor, modelo) -> Price; si falta, price_value
        self.logs: dict = {}  # request_id -> estado
        self.closed: dict = {}  # request_id -> argumentos del cierre o de la liberación
        self.cache: dict = {}  # cache_key -> CachedResponse

    async def price(self, provider, model):
        return self.prices.get((provider, model), self.price_value)

    async def reserve(self, r, latency_ms):
        if self.spent + r.estimated_cost > self.budget:
            self.logs[r.request_id] = "rejected_budget"
            return False
        self.spent += r.estimated_cost
        self.logs[r.request_id] = "reserved"
        return True

    async def settle(self, r, *, cost, **kwargs):
        self.spent += cost - r.estimated_cost
        self.logs[r.request_id] = "success"
        self.closed[r.request_id] = {"cost": cost, **kwargs}

    async def release(self, r, **kwargs):
        self.spent -= r.estimated_cost
        self.logs[r.request_id] = "provider_error"
        self.closed[r.request_id] = kwargs

    async def cache_lookup(self, cache_key):
        return self.cache.get(cache_key)

    async def cache_store(self, cache_key, model_alias, cached, ttl_s):
        self.cache[cache_key] = cached
