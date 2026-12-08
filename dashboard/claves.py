"""Administración de las API keys desde el dashboard (#58). Sin Streamlit, para poder probarla.

Hace lo mismo que scripts/generar_api_key.py: la clave se genera aquí, se muestra una sola vez y en
la base queda solo su SHA-256 y un prefijo no secreto. Las sentencias son las de db/queries/claves/.
"""

import hashlib
import hmac
import os
import secrets
from pathlib import Path

import pandas as pd

import data

SQL_DIR = Path(__file__).resolve().parents[1] / "db" / "queries" / "claves"
SQL: dict[str, str] = {p.stem: p.read_text(encoding="utf-8") for p in SQL_DIR.glob("*.sql")}
REQUIRED = ("equipos", "listar", "crear", "revocar")

_missing = [name for name in REQUIRED if name not in SQL]
if _missing:
    raise RuntimeError(f"Faltan sentencias en {SQL_DIR}: {', '.join(_missing)}")

PREFIJO = "sk-gw-"
# El prefijo guardado: el fijo y 8 caracteres aleatorios, como en generar_api_key.py.
LARGO_PREFIJO = len(PREFIJO) + 8
BYTES_ALEATORIOS = 32  # 256 bits


def nueva_clave() -> str:
    return PREFIJO + secrets.token_urlsafe(BYTES_ALEATORIOS)


def hash_de(clave: str) -> str:
    """SHA-256 en hexadecimal minúscula: lo que busca el gateway al autenticar."""
    return hashlib.sha256(clave.encode("utf-8")).hexdigest()


def admin_password() -> str:
    """Vacía: la página está desactivada."""
    return os.environ.get("DASHBOARD_ADMIN_PASSWORD", "")


def contraseña_valida(intento: str) -> bool:
    """Comparación en tiempo constante; nunca vale si no hay contraseña configurada."""
    esperada = admin_password()
    return bool(esperada) and hmac.compare_digest(intento.encode("utf-8"), esperada.encode("utf-8"))


def equipos() -> pd.DataFrame:
    return data.run(SQL["equipos"], {})


def listar() -> pd.DataFrame:
    return data.run(SQL["listar"], {})


def crear(team_id) -> str:
    """Registra una clave nueva del equipo y la devuelve: es la única vez que existe completa."""
    clave = nueva_clave()
    data.run(
        SQL["crear"],
        {"key_hash": hash_de(clave), "team_id": team_id, "key_prefix": clave[:LARGO_PREFIJO]},
    )
    return clave  # después del COMMIT: nunca se muestra una clave que no quedó guardada


def revocar(key_hash: str) -> bool:
    """True si la revocó; False si ya estaba revocada."""
    return not data.run(SQL["revocar"], {"key_hash": key_hash}).empty
