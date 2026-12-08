"""Autenticación por API key (informe §5.2, paso 2): solo el hash llega a la base."""

import hashlib
import uuid
from typing import Annotated

import psycopg
from fastapi import Depends, Header
from psycopg_pool import AsyncConnectionPool, PoolTimeout

from app.db import get_pool
from app.errors import database_unavailable, invalid_api_key

# Copiada de docs/modelo-datos.md («Autenticación»): lectura puntual por PK, sin caché.
AUTH_SQL = """
SELECT team_id
FROM   api_keys
WHERE  key_hash = %(key_hash)s
  AND  status   = 'active';
"""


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
    authorization: Annotated[str | None, Header()] = None,
) -> uuid.UUID:
    """Devuelve el team_id de la clave activa o corta con 401. La clave no se registra nunca."""
    token = bearer_token(authorization)
    if token is None:
        raise invalid_api_key()
    try:
        async with pool.connection() as conn:
            cursor = await conn.execute(AUTH_SQL, {"key_hash": hash_api_key(token)})
            row = await cursor.fetchone()
    except (psycopg.Error, PoolTimeout, OSError) as exc:
        raise database_unavailable() from exc
    if row is None:
        raise invalid_api_key()
    return row[0]
