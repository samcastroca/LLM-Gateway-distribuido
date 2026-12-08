"""Autenticación por API key (informe §5.2, paso 2): solo el hash llega a la base."""

import hashlib
import uuid
from typing import Annotated

from fastapi import Depends, Header
from psycopg_pool import AsyncConnectionPool

from app.config import Settings, get_settings
from app.db import get_pool
from app.errors import invalid_api_key
from app.retry import with_retries
from app.sql import SQL


def hash_api_key(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def bearer_token(authorization: str | None) -> str | None:
    if not authorization:
        return None
    scheme, _, token = authorization.partition(" ")
    token = token.strip()
    return token if scheme.lower() == "bearer" and token else None


async def require_team(
    pool: Annotated[AsyncConnectionPool, Depends(get_pool)],
    settings: Annotated[Settings, Depends(get_settings)],
    authorization: Annotated[str | None, Header()] = None,
) -> uuid.UUID:
    """Devuelve el team_id de la clave activa o corta con 401. La clave no se registra nunca."""
    token = bearer_token(authorization)
    if token is None:
        raise invalid_api_key()
    key_hash = hash_api_key(token)

    async def operation():
        async with pool.connection() as conn:
            return await (
                await conn.execute(SQL["authenticate"], {"key_hash": key_hash})
            ).fetchone()

    # Lectura: se repite sin más ante fallos de la base; agotado el plazo, 503.
    row = await with_retries(operation, deadline=settings.db_retry_deadline)
    if row is None:
        raise invalid_api_key()
    return row[0]
