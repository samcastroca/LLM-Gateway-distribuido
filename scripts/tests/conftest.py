"""Base de datos para los tests de integración.

Los tests que piden el fixture `base` corren solo con YSQL_PRUEBAS_PORT definido (15433 para el
clúster vía HAProxy, 5434 para yb-dev); sin él se saltan, como en el CI. Cada módulo usa su propia
base, creada con db/schema.sql y db/seed.sql y borrada al terminar.
"""

import os
from pathlib import Path

import psycopg
import pytest

RAIZ = Path(__file__).resolve().parents[2]
PUERTO = os.environ.get("YSQL_PRUEBAS_PORT")


def conectar(dbname: str) -> psycopg.Connection:
    return psycopg.connect(
        host="127.0.0.1",
        port=int(PUERTO),
        dbname=dbname,
        user="yugabyte",
        password="yugabyte",
        autocommit=True,
        connect_timeout=5,
    )


@pytest.fixture(scope="module")
def base(request):
    """Conexión (autocommit) a una base nueva con el esquema y el seed, solo para este módulo."""
    if not PUERTO:
        pytest.skip("sin YSQL_PRUEBAS_PORT: no hay base")
    nombre = "prueba_" + request.module.__name__.removeprefix("test_")
    with conectar("yugabyte") as admin:
        admin.execute(f"DROP DATABASE IF EXISTS {nombre}")
        admin.execute(f"CREATE DATABASE {nombre}")
    with conectar(nombre) as conn:
        for archivo in ("schema.sql", "seed.sql"):
            conn.execute((RAIZ / "db" / archivo).read_text(encoding="utf-8"))
        yield conn
    with conectar("yugabyte") as admin:
        admin.execute(f"DROP DATABASE IF EXISTS {nombre}")


@pytest.fixture
def conectar_base(base):
    """Fábrica de conexiones nuevas a la base del módulo (para simular otra instancia)."""
    return lambda: conectar(base.info.dbname)
