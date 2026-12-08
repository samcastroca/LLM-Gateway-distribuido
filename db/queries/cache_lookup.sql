/*+ IndexScan(response_cache response_cache_pkey) */
-- Caché (#24): la respuesta guardada para esta petición, si no venció. 0 filas: no hay acierto.
--
-- Contrato: docs/modelo-datos.md, «Caché de respuestas».
-- Texto idéntico al contrato. Parámetros de psycopg con nombre: lo ejecuta la aplicación.
-- La primera línea es un hint de pg_hint_plan y debe quedar primera: fuerza la lectura
-- por clave primaria (ver «Planes» en el contrato).

SELECT provider, model, response, finish_reason, prompt_tokens, completion_tokens
FROM   response_cache
WHERE  cache_key  = %(cache_key)s
  AND  expires_at > now();
