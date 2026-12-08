"""Errores con el formato de OpenAI y contexto de cada petición (docs/contrato-api.md)."""

import uuid

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.config import get_settings


class APIError(Exception):
    def __init__(
        self,
        status: int,
        type: str,
        code: str,
        message: str,
        param: str | None = None,
        headers: dict[str, str] | None = None,
    ):
        super().__init__(message)
        self.status = status
        self.type = type
        self.code = code
        self.message = message
        self.param = param
        self.headers = headers or {}


def invalid_api_key() -> APIError:
    # Mismo mensaje si falta la clave, no existe o está revocada: no se revela cuál fue.
    return APIError(
        401,
        "authentication_error",
        "invalid_api_key",
        "API key inválida o ausente.",
        headers={"x-should-retry": "false"},
    )


def database_unavailable() -> APIError:
    # Fail closed: sin base no se aprueba nada. El cliente puede reintentar cuando vuelva.
    return APIError(
        503,
        "service_unavailable_error",
        "database_unavailable",
        "La base de datos no está disponible; no se procesó la petición.",
        headers={"x-should-retry": "true", "Retry-After": "2"},
    )


def configure_api(app: FastAPI) -> None:
    """Instala el id de petición, las cabeceras comunes y el formato de error del contrato."""

    @app.middleware("http")
    async def request_context(request: Request, call_next):
        request.state.request_id = str(uuid.uuid4())
        response = await call_next(request)
        response.headers["X-Request-Id"] = request.state.request_id
        response.headers["X-Gateway-Instance"] = get_settings().gateway_instance
        return response

    @app.exception_handler(APIError)
    async def api_error_handler(request: Request, exc: APIError) -> JSONResponse:
        body = {
            "error": {
                "message": f"{exc.message} (request_id {request.state.request_id})",
                "type": exc.type,
                "param": exc.param,
                "code": exc.code,
            }
        }
        return JSONResponse(body, status_code=exc.status, headers=exc.headers)
