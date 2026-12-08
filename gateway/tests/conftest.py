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
