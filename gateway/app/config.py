"""Configuración del gateway, leída de variables de entorno (ver .env.example)."""

from functools import lru_cache

from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    db_host: str = "haproxy"
    db_port: int = 5433
    db_name: str = "yugabyte"
    db_user: str = "yugabyte"
    db_password: str  # obligatoria: solo llega por entorno, nunca escrita en el código
    # Segundos máximos para obtener una conexión y responder SELECT 1; con la base caída,
    # /health responde 503 en este tiempo en lugar de quedarse colgado.
    db_connect_timeout: float = 2.0
    gateway_instance: str = "gateway-local"


@lru_cache
def get_settings() -> Settings:
    return Settings()
