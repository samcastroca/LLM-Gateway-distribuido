"""Pool de conexiones a YugabyteDB (siempre a través de HAProxy en el sistema completo)."""

import asyncio

from fastapi import Request
from psycopg.conninfo import make_conninfo
from psycopg_pool import AsyncConnectionPool

from app.config import Settings


def create_pool(settings: Settings) -> AsyncConnectionPool:
    """Crea el pool sin abrirlo: lo abre el lifespan de la aplicación."""
    conninfo = make_conninfo(
        host=settings.db_host,
        port=settings.db_port,
        dbname=settings.db_name,
        user=settings.db_user,
        password=settings.db_password,
        connect_timeout=max(1, round(settings.db_connect_timeout)),
        application_name=settings.gateway_instance,
        options=f"-c statement_timeout={settings.db_statement_timeout_ms}",
    )
    return AsyncConnectionPool(
        conninfo,
        open=False,
        # Cada sentencia confirma sola (la reserva queda firme antes de llamar al proveedor);
        # el cierre abre su propia transacción.
        kwargs={"autocommit": True},
        min_size=1,
        max_size=10,
        # Espera máxima por una conexión libre: con la base caída, fail closed en segundos.
        timeout=settings.db_connect_timeout,
        # Descarta conexiones rotas (p. ej. a un nodo apagado) antes de entregarlas.
        check=AsyncConnectionPool.check_connection,
        name=settings.gateway_instance,
    )


def get_pool(request: Request) -> AsyncConnectionPool:
    """Dependencia de FastAPI: el pool que abrió el lifespan."""
    return request.app.state.pool


async def database_ok(pool: AsyncConnectionPool, timeout: float) -> bool:
    """True si la base responde SELECT 1 dentro de `timeout` segundos. Nunca lanza."""
    try:
        async with asyncio.timeout(timeout):
            async with pool.connection(timeout=timeout) as conn:
                await conn.execute("SELECT 1")
        return True
    except Exception:
        return False
