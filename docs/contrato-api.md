# Contrato de la API del gateway

> **Estado: borrador.** Lo completa el issue #2 (@samcastroca) y lo aprueba @LuisCastillo04.
> Después de aprobado, todo cambio de endpoint, campo o código de error pasa primero por aquí.

El gateway imita la API de OpenAI: un cliente existente funciona cambiando solo `base_url` y usando
la API key de su equipo.

## Endpoints

| Método y ruta | Uso |
|---|---|
| `POST /v1/chat/completions` | petición de chat, sin streaming |
| `GET /v1/models` | modelos disponibles (de `model_prices`) |
| `GET /health` | estado de la instancia y de la conexión a la base |

Autenticación: `Authorization: Bearer <api_key>`.

## Errores

Cuerpo con el formato de error de OpenAI: `{"error": {"message", "type", "code"}}`. El issue #2
fija `type` y `code` de cada caso.

| HTTP | Cuándo |
|---|---|
| 400 | petición inválida o `stream=true` |
| 401 | falta la clave, no existe o está revocada |
| 429 | la reserva no alcanza el presupuesto |
| 502 | todos los proveedores fallaron |
| 503 | la base no está disponible (sin quórum): fail closed |

## Cabeceras de respuesta

- `X-Gateway-Instance`: instancia que atendió (evidencia del balanceo, issue #14).
