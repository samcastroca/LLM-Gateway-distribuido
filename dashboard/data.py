"""Acceso a la base del dashboard: las consultas de db/queries/dashboard/ (issue #15), tal cual.

Sin Streamlit, para poder probarlo. Cada consulta abre una conexión corta por HAProxy: si un nodo
se apaga, la siguiente conexión va a uno vivo, sin pool que limpiar.
"""

import os
import re
from pathlib import Path

import pandas as pd
import psycopg

QUERIES_DIR = Path(__file__).resolve().parents[1] / "db" / "queries" / "dashboard"
QUERIES: dict[str, str] = {p.stem: p.read_text(encoding="utf-8") for p in QUERIES_DIR.glob("*.sql")}
REQUIRED = ("nodos", "gasto", "errores", "peticiones", "latencia", "tablets")

_missing = [name for name in REQUIRED if name not in QUERIES]
if _missing:
    raise RuntimeError(f"Faltan consultas en {QUERIES_DIR}: {', '.join(_missing)}")

# Con un nodo apagado, nodos.sql tarda ~5 s en dar por vencida la llamada a ese nodo.
STATEMENT_TIMEOUT_MS = 10_000
CONNECT_TIMEOUT_S = 2


class DatabaseUnavailable(Exception):
    """La base no respondió: el panel lo muestra en lugar de romperse."""


def parameters(name: str) -> set[str]:
    """Parámetros %(nombre)s que espera una consulta (solo fuera de los comentarios)."""
    sql = "\n".join(
        line for line in QUERIES[name].splitlines() if not line.lstrip().startswith("--")
    )
    return set(re.findall(r"%\((\w+)\)s", sql))


def connect() -> psycopg.Connection:
    return psycopg.connect(
        host=os.environ.get("DB_HOST", "127.0.0.1"),
        port=int(os.environ.get("DB_PORT", "15433")),
        dbname=os.environ.get("DB_NAME", "yugabyte"),
        user=os.environ.get("DB_USER", "yugabyte"),
        password=os.environ.get("DB_PASSWORD", "yugabyte"),
        connect_timeout=CONNECT_TIMEOUT_S,
        autocommit=True,
        options=f"-c statement_timeout={STATEMENT_TIMEOUT_MS}",
        application_name="dashboard",
    )


def query(name: str, params: dict | None = None) -> pd.DataFrame:
    """Ejecuta db/queries/dashboard/<name>.sql y devuelve sus filas con sus columnas."""
    params = params or {}
    missing = parameters(name) - params.keys()
    if missing:
        raise ValueError(f"{name}.sql necesita {sorted(missing)}")
    return run(QUERIES[name], params)


def run(sql: str, params: dict) -> pd.DataFrame:
    """Ejecuta una sentencia de db/queries/ y devuelve sus filas (también las de un RETURNING)."""
    try:
        with connect() as conn, conn.cursor() as cur:
            cur.execute(sql, params)
            columns = [c.name for c in cur.description]
            return pd.DataFrame(cur.fetchall(), columns=columns)
    except psycopg.Error as exc:
        first_line = (str(exc).strip().splitlines() or [type(exc).__name__])[0]
        raise DatabaseUnavailable(first_line[:160]) from exc
