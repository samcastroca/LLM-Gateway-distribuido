-- Caché (#24): guarda la respuesta de un proveedor real por ttl_s segundos. Si la clave ya existía
-- (vencida, o escrita a la vez por otra instancia), la reemplaza: es idempotente.
--
-- Contrato: docs/modelo-datos.md, «Caché de respuestas».
-- Texto idéntico al contrato. Parámetros de psycopg con nombre: lo ejecuta la aplicación.

INSERT INTO response_cache (cache_key, model_alias, provider, model, response, finish_reason,
                            prompt_tokens, completion_tokens, expires_at)
VALUES (%(cache_key)s, %(model_alias)s, %(provider)s, %(model)s, %(response)s, %(finish_reason)s,
        %(prompt_tokens)s, %(completion_tokens)s, now() + make_interval(secs => %(ttl_s)s))
ON CONFLICT (cache_key) DO UPDATE
SET    model_alias       = EXCLUDED.model_alias,
       provider          = EXCLUDED.provider,
       model             = EXCLUDED.model,
       response          = EXCLUDED.response,
       finish_reason     = EXCLUDED.finish_reason,
       prompt_tokens     = EXCLUDED.prompt_tokens,
       completion_tokens = EXCLUDED.completion_tokens,
       created_at        = now(),
       expires_at        = EXCLUDED.expires_at;
