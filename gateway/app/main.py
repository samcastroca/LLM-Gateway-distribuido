"""Aplicación FastAPI del gateway. Contrato en docs/contrato-api.md."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import Depends, FastAPI
from fastapi.responses import JSONResponse
from psycopg_pool import AsyncConnectionPool

from app.config import Settings, get_settings
from app.db import create_pool, database_ok, get_pool
from app.errors import configure_api
from app.providers import MockProvider
from app.v1 import router as v1_router


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    pool = create_pool(settings)
    # wait=False: arranca aunque la base esté caída; fail closed se decide en cada petición.
    await pool.open(wait=False)
    app.state.pool = pool
    app.state.providers = {
        "mock": MockProvider(settings.mock_latency_ms, settings.mock_error_rate),
    }
    try:
        yield
    finally:
        await pool.close()


app = FastAPI(title="LLM Gateway", lifespan=lifespan)
configure_api(app)
app.include_router(v1_router)


@app.get("/health")
async def health(
    pool: Annotated[AsyncConnectionPool, Depends(get_pool)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> JSONResponse:
    ok = await database_ok(pool, settings.db_connect_timeout)
    body = {
        "status": "ok" if ok else "degraded",
        "instance": settings.gateway_instance,
        "database": "ok" if ok else "unavailable",
    }
    return JSONResponse(body, status_code=200 if ok else 503)
