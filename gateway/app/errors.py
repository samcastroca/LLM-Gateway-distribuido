"""Errores con el formato de OpenAI y contexto de cada petición (docs/contrato-api.md)."""

import uuid

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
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


def invalid_request(code: str, message: str, param: str | None) -> APIError:
    """400: petición que no cumple el contrato (no se cobra ni se registra)."""
    return APIError(400, "invalid_request_error", code, message, param, {"x-should-retry": "false"})


def model_not_found(alias: str) -> APIError:
    return APIError(
        404,
        "invalid_request_error",
        "model_not_found",
        f"El modelo '{alias}' no existe. Consulte GET /v1/models.",
        "model",
        {"x-should-retry": "false"},
    )


def budget_exceeded() -> APIError:
    # Reintentar no sirve: el saldo no vuelve solo. x-should-retry evita que el SDK repita.
    return APIError(
        429,
        "insufficient_quota",
        "budget_exceeded",
        "El presupuesto del equipo no alcanza para esta petición.",
        headers={"x-should-retry": "false"},
    )


def all_providers_failed() -> APIError:
    # Sin x-should-retry: el SDK aplica su política por defecto para un 5xx.
    return APIError(
        502, "api_error", "all_providers_failed", "Ningún proveedor pudo responder la petición."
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

    @app.exception_handler(RequestValidationError)
    async def validation_error_handler(request: Request, exc: RequestValidationError):
        # FastAPI respondería 422; el contrato pide 400 invalid_request con el campo en `param`.
        first = exc.errors()[0]
        loc = [str(part) for part in first["loc"] if part != "body"]
        error = invalid_request(
            "invalid_request", f"Petición inválida: {first['msg']}.", ".".join(loc) or None
        )
        return await api_error_handler(request, error)
