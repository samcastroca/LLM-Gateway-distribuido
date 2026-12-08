# Contrato de la API del gateway

> Contrato entre frentes (issue #2). Todo cambio de endpoint, campo, código de error o regla de
> costo pasa primero por este archivo, en un PR que apruebe el otro integrante.

El gateway imita la API de Chat Completions de OpenAI: un cliente existente funciona cambiando solo
`base_url` y usando la API key de su equipo. Implementa un subconjunto: respuestas completas de
texto, sin streaming ni herramientas.

## Generalidades

| | |
|---|---|
| URL base | `http://localhost:${GATEWAY_PORT}/v1` (entrada por Nginx) |
| Autenticación | `Authorization: Bearer <api_key>` en todo `/v1/*` |
| Formato | JSON en petición y respuesta |
| Streaming | no soportado |

Cabeceras de respuesta, en **toda** respuesta de `/v1/*` (también en los errores):

| Cabecera | Valor |
|---|---|
| `X-Request-Id` | UUID de la petición. Es `request_logs.request_id` y aparece en el `id` de la respuesta. |
| `X-Gateway-Instance` | instancia que atendió (`gateway-1`, `gateway-2`), valor de `GATEWAY_INSTANCE`. |
| `X-Gateway-Cache` | solo en `POST /v1/chat/completions` con la caché encendida (`CACHE_TTL_S > 0`): `hit` si la respuesta salió de la caché, `miss` si no. |

## Modelos: alias lógicos

El cliente no pide un modelo de un proveedor sino un **alias** (p. ej. `chat-default`). Cada alias
tiene una cadena ordenada de modelos reales en distintos proveedores, p. ej.
`chat-default → gemini (nube) → llama local (Ollama) → mock`. Si un proveedor falla, el gateway
pasa al siguiente de la cadena (#16).

- Los alias y sus cadenas son configuración del gateway.
- Los precios son por **modelo real** y viven en `model_prices`.
- La respuesta devuelve en `model` el modelo real que respondió; `request_logs` guarda el alias y
  el modelo real.
- Un eslabón falla si el proveedor da error de red, timeout, HTTP distinto de 200, una respuesta
  sin texto o no tiene clave configurada. El log guarda en `attempts` cuántos eslabones se probaron
  y, si todos fallan, en `error` un resumen de cada fallo (nunca la clave).

| Alias | Cadena (proveedor / modelo de `model_prices`) | Uso |
|---|---|---|
| `chat-default` | `gemini/gemini-3.5-flash-lite` → `ollama/llama3.2:1b` → `mock/mock-1` | general: nube, local y simulado |
| `gemini` | `gemini/gemini-3.5-flash-lite` | solo la nube |
| `ollama` | `ollama/llama3.2:1b` | solo el modelo local, sin costo |
| `mock` | `mock/mock-1` | pruebas de carga |

## `POST /v1/chat/completions`

### Petición

| Campo | Tipo | Regla |
|---|---|---|
| `model` | string | **Obligatorio.** Alias. Desconocido → 404 `model_not_found`. |
| `messages` | array | **Obligatorio**, no vacío. Cada elemento: `role` ∈ `system`, `user`, `assistant`, `tool`; `content` string. Con herramientas (#62): un mensaje `assistant` puede traer `tool_calls` y `content` null; uno `tool` lleva `tool_call_id`. Otras combinaciones → 400 con `param` `messages.N`. |
| `max_completion_tokens` | entero > 0 | Límite de tokens de salida. Si vienen este y `max_tokens`, manda este. |
| `max_tokens` | entero > 0 | Nombre antiguo del anterior; se acepta por compatibilidad. |
| `temperature`, `top_p` | número | Se reenvían al proveedor. |
| `stop` | string o array | Se reenvía al proveedor. |
| `response_format` | objeto | Salida en JSON (#60). `{"type": "text"}` (por defecto), `{"type": "json_object"}` o `{"type": "json_schema", "json_schema": {"name": ..., "schema": {...}}}`. Se reenvía a Ollama y Gemini; el mock responde un JSON mínimo que cumple el esquema. Cualquier otra forma → 400 `invalid_request` con `param` que empieza por `response_format`. |
| `stream` | booleano | `true` → 400 `stream_not_supported`. `false` o ausente: normal. |
| `n` | entero | Mayor que 1 → 400 `unsupported_parameter`. |
| `tools` | array | Herramientas (#62), solo de tipo `function` (`name`: letras, números, `_` y `-`, hasta 64). Se reenvían a Ollama y Gemini. |
| `tool_choice` | string u objeto | `none`, `auto`, `required` o `{"type": "function", "function": {"name": ...}}` (debe estar en `tools`). Se reenvía. |
| `parallel_tool_calls` | booleano | Se reenvía. |
| `functions`, `function_call` | — | La forma antigua de las herramientas: presentes → 400 `unsupported_parameter`. |

- **Límite efectivo de salida**: `max_completion_tokens` → `max_tokens` → `DEFAULT_MAX_TOKENS`.
  Si supera `MAX_TOKENS_LIMIT` → 400 `max_tokens_too_large`. El gateway **siempre** envía este límite
  al proveedor, aunque el cliente no lo haya mandado.
- `content` que no sea string (imágenes, partes múltiples) → 400 `invalid_request`.
- Los campos que no aparecen en la tabla se ignoran (el SDK de OpenAI envía campos adicionales).
- **Salida en JSON:** con `json_schema`, Ollama y Gemini restringen la generación al esquema; es lo
  que usan `client.chat.completions.parse(response_format=Modelo)` del SDK y
  `with_structured_output(Modelo)` de LangChain. El límite de salida sigue aplicando: un JSON cortado
  por `max_tokens` llega con `finish_reason: "length"` y no se puede parsear.

```json
{
  "model": "chat-default",
  "messages": [
    {"role": "system", "content": "Eres un asistente conciso."},
    {"role": "user", "content": "¿Qué es Raft?"}
  ],
  "max_completion_tokens": 200,
  "temperature": 0.2
}
```

### Respuesta 200

Objeto `chat.completion` de OpenAI. `id` es `chatcmpl-` seguido del `X-Request-Id`.

```json
{
  "id": "chatcmpl-3f2b8c1e-9a4d-4e7b-8c55-1d2e3f4a5b6c",
  "object": "chat.completion",
  "created": 1796688000,
  "model": "gemini-3.5-flash-lite",
  "choices": [
    {
      "index": 0,
      "message": {"role": "assistant", "content": "Raft es un algoritmo de consenso..."},
      "finish_reason": "stop"
    }
  ],
  "usage": {"prompt_tokens": 24, "completion_tokens": 57, "total_tokens": 81}
}
```

Con herramientas, si el modelo pide llamarlas: `message.content` es null, `message.tool_calls` trae
`[{"id", "type": "function", "function": {"name", "arguments"}}]` (`arguments` es JSON en texto) y
`finish_reason` es `tool_calls`. Una llamada de Gemini trae además `extra_content` con la firma de su
razonamiento: el cliente debe devolverla tal cual en el mensaje `assistant` del turno siguiente. Si no
la devuelve (LangChain no la conserva), el gateway envía a Gemini el valor de reemplazo que documenta
Google (`skip_thought_signature_validator`).

`finish_reason` es `stop`, `length` (se alcanzó el límite de salida) o `tool_calls`. Los modelos reales y sus
precios están en `db/seed.sql` (#8); las cadenas de cada alias, en la configuración del gateway (#16).

## Regla de costo

Decide el 429, así que es parte del contrato. Los precios salen de `model_prices`, en **USD por
millón de tokens** (`input_usd_per_mtok`, `output_usd_per_mtok`). Se calcula con `decimal.Decimal`,
nunca con `float`: el resultado tiene exactamente 12 decimales, la escala de `spent`
([`modelo-datos.md`](modelo-datos.md#convenciones)).

**Reserva (antes de llamar al proveedor):**

```
tokens_entrada_max = Σ por mensaje (bytes_utf8(role) + bytes_utf8(content) + MESSAGE_OVERHEAD_TOKENS
                                    + bytes_utf8(json(tool_calls)) + bytes_utf8(tool_call_id))
                     + [con tools] bytes_utf8(json(tools)) + TOOLS_OVERHEAD_TOKENS
costo_estimado     = ( tokens_entrada_max × max(input_usd_per_mtok de la cadena)
                     + limite_salida      × max(output_usd_per_mtok de la cadena) ) / 1 000 000
```

- En los tokenizers de los LLM actuales (BPE, SentencePiece) cada token de texto cubre al menos un
  byte, así que `bytes_utf8` es una **cota superior** de los tokens de entrada sin depender del
  tokenizer de cada proveedor. `MESSAGE_OVERHEAD_TOKENS` cubre los tokens especiales que agrega la
  plantilla de chat por mensaje.
- **Herramientas (#62):** el proveedor pone su definición en el prompt, así que cuentan por bytes,
  igual que las llamadas y resultados de los mensajes. `TOOLS_OVERHEAD_TOKENS` (256) cubre el texto
  fijo con que la plantilla las presenta. Medido en Ollama: ~85 tokens fijos, y cada herramienta
  cuesta ~4 bytes por token (una de 305 bytes, 68 tokens). Con Ollama, Gemini y el mock, el costo real
  quedó entre el 2 % y el 17 % de lo reservado.
- Se usa el precio **máximo** de la cadena porque no se sabe de antemano qué proveedor responderá.
- Como el límite de salida siempre se reenvía, el costo real nunca supera el estimado, y el cierre
  nunca deja `spent` por encima del presupuesto.

**Cierre (con la respuesta):**

```
costo_real = ( usage.prompt_tokens     × input_usd_per_mtok
             + usage.completion_tokens × output_usd_per_mtok ) / 1 000 000
```

con los precios del modelo que respondió; se ajusta `spent` con `costo_real − costo_estimado`.

Qué tokens se cobran:

- **Salida**: `max(usage.completion_tokens, usage.total_tokens − usage.prompt_tokens)`. Algunos
  proveedores no cuentan el razonamiento en `completion_tokens` pero sí en `total_tokens`; se
  cobra lo que facturan. La respuesta al cliente informa esos mismos tokens en `usage`.
- **Sin `usage`** en la respuesta del proveedor: se cobra la cota superior (entrada por bytes y
  salida igual al límite) con el precio de ese modelo. Nunca supera lo reservado, y nunca se cobra
  de menos.

## `GET /v1/models`

Lista los alias en el formato de OpenAI.

```json
{
  "object": "list",
  "data": [
    {"id": "chat-default", "object": "model", "created": 1796688000, "owned_by": "llm-gateway"},
    {"id": "mock", "object": "model", "created": 1796688000, "owned_by": "llm-gateway"}
  ]
}
```

## `GET /health`

Sin autenticación y fuera de `/v1`. Comprueba la instancia y la base (`SELECT 1` vía HAProxy).

| HTTP | Cuerpo |
|---|---|
| 200 | `{"status": "ok", "instance": "gateway-1", "database": "ok"}` |
| 503 | `{"status": "degraded", "instance": "gateway-1", "database": "unavailable"}` |

## Errores

Formato de error de OpenAI, con el `X-Request-Id` también en el mensaje para facilitar la búsqueda:

```json
{
  "error": {
    "message": "El presupuesto del equipo no alcanza para esta petición (request_id 3f2b8c1e-...).",
    "type": "insufficient_quota",
    "param": null,
    "code": "budget_exceeded"
  }
}
```

| HTTP | `type` | `code` | `param` | Cuándo | `x-should-retry` |
|---|---|---|---|---|---|
| 400 | `invalid_request_error` | `invalid_request` | campo | JSON inválido, falta `model`/`messages`, `role` o `content` inválidos | `false` |
| 400 | `invalid_request_error` | `stream_not_supported` | `stream` | `stream: true` | `false` |
| 400 | `invalid_request_error` | `unsupported_parameter` | campo | `n > 1`, `functions`, `function_call` | `false` |
| 400 | `invalid_request_error` | `max_tokens_too_large` | el campo enviado (`max_completion_tokens` o `max_tokens`) | límite de salida > `MAX_TOKENS_LIMIT` | `false` |
| 401 | `authentication_error` | `invalid_api_key` | `null` | falta la clave, no existe o está revocada (mismo mensaje en los tres casos) | `false` |
| 404 | `invalid_request_error` | `model_not_found` | `model` | alias desconocido | `false` |
| 429 | `insufficient_quota` | `budget_exceeded` | `null` | la reserva atómica no actualizó ninguna fila | `false` |
| 502 | `api_error` | `all_providers_failed` | `null` | todos los proveedores de la cadena fallaron; la reserva se liberó | (sin cabecera) |
| 503 | `service_unavailable_error` | `database_unavailable` | `null` | la base no responde tras los reintentos (sin quórum): **fail closed**. Si falla antes de la reserva, no se cobra ni se llama al proveedor; si falla en el cierre, la respuesta del proveedor no se entrega y la reserva queda retenida | `true`, con `Retry-After: 2` |

**Por qué `x-should-retry`:** el SDK de OpenAI reintenta por su cuenta los 429 y los 5xx, salvo que
la respuesta diga `x-should-retry: false`. Un 429 por presupuesto no se arregla reintentando, así que
se marca `false`; el 503 sí puede resolverse cuando el clúster recupera la mayoría, así que se marca
`true`.

## Qué se registra

| Resultado | `request_logs` | `request_payloads` | Efecto en `spent` |
|---|---|---|---|
| 200 | sí: la reserva lo crea en `reserved` y el cierre lo pasa a `success`, con costo real | sí | `+ costo_real` |
| 200 desde la caché | igual que un 200, con `provider = 'cache'`, costo 0 y `attempts = 0` | sí | ninguno |
| 502 | sí: pasa de `reserved` a `provider_error`, costo 0 | no | ninguno (reserva liberada) |
| 429 | sí, estado `rejected_budget`, costo 0 | no | ninguno |
| 400, 401, 404 | no | no | ninguno |
| 503 antes de la reserva | no (la base no está disponible) | no | ninguno |
| 503 en el cierre | queda en `reserved` | no | `+ costo_estimado` (reserva retenida) |

**Caché de respuestas** (opcional, [ADR 0005](adr/0005-cache-de-respuestas.md)). Con
`CACHE_TTL_S > 0`, una petición idéntica a otra del mismo equipo (alias, mensajes, límite de salida,
`temperature`, `top_p`, `stop`) dentro del TTL recibe la misma respuesta sin llamar a ningún
proveedor. Pasa igual por la reserva (sin saldo, 429) y el cierre, y cobra 0. `model` y `usage` son
los de la respuesta original.

Los estados, las sentencias de cada paso y las reglas de reintento están en
[`modelo-datos.md`](modelo-datos.md) ([ADR 0004](adr/0004-reserva-con-registro.md)).

## Configuración

| Variable | Por defecto | Uso |
|---|---|---|
| `DEFAULT_MAX_TOKENS` | `512` | límite de salida si el cliente no envía ninguno |
| `MAX_TOKENS_LIMIT` | `4096` | límite máximo aceptado |
| `MESSAGE_OVERHEAD_TOKENS` | `16` | tokens de plantilla por mensaje en la estimación |
| `TOOLS_OVERHEAD_TOKENS` | `256` | tokens fijos de la plantilla de herramientas en la estimación (#62) |
| `GATEWAY_INSTANCE` | — | valor de `X-Gateway-Instance` |
| `CACHE_TTL_S` | `0` | segundos que vale una respuesta en la caché; 0 la apaga ([ADR 0005](adr/0005-cache-de-respuestas.md)) |

## Ejemplos

**curl:**

```bash
curl -s http://localhost:8080/v1/chat/completions \
  -H "Authorization: Bearer $API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"model": "mock", "messages": [{"role": "user", "content": "Hola"}]}'
```

Equipo sin saldo:

```
HTTP/1.1 429 Too Many Requests
x-should-retry: false
X-Request-Id: 7c9e...

{"error": {"message": "El presupuesto del equipo no alcanza ...", "type": "insufficient_quota", "param": null, "code": "budget_exceeded"}}
```

**SDK `openai` de Python** (solo cambian `base_url` y `api_key`):

```python
from openai import OpenAI

client = OpenAI(base_url="http://localhost:8080/v1", api_key="<api key del equipo>")
respuesta = client.chat.completions.create(
    model="chat-default",
    messages=[{"role": "user", "content": "¿Qué es Raft?"}],
    max_completion_tokens=200,
)
print(respuesta.choices[0].message.content, respuesta.usage)
```

## Medido con los proveedores reales (#16)

- **Gemini** (`gemini-3.5-flash-lite`, endpoint compatible, diciembre de 2026): en 7 respuestas
  `usage` llegó siempre, con `total_tokens = prompt_tokens + completion_tokens`, y la salida nunca
  superó `max_tokens` (20 → 16 tokens y 80 → 76 tokens con `finish_reason=length`; sin recorte,
  de 34 a 381). El razonamiento de Gemini 3 no se factura aparte del límite, así que la cota
  superior se cumple. Si algún día `total_tokens` superara `prompt + completion`, la regla de
  arriba lo cobra igual.
- **Ollama** (`llama3.2:1b`): `usage` estándar; `max_tokens` se traduce a `num_predict`, que
  también acota el razonamiento.
- Gemini respondió una vez **503 `UNAVAILABLE`** («high demand»): es un fallo de proveedor y
  `chat-default` pasa a Ollama.
