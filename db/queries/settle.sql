/*+ IndexScan(request_logs request_logs_pkey) NestLoop(c u) IndexScan(u team_usage_pkey) */
-- Paso 4a, sentencia 1 de 2. Cierre (200), en UNA transacción con settle_payload.sql: el log
-- pasa de 'reserved' a 'success' y spent se ajusta con la estimación guardada en el log.
-- 0 filas: la petición ya estaba cerrada (ver Reintentos) -> ROLLBACK y responder 200.
--
-- Contrato: docs/modelo-datos.md, «4a. Cierre (200): una transacción».
-- Texto idéntico al contrato. Parámetros de psycopg con nombre: lo ejecuta la aplicación.
-- La primera línea es un hint de pg_hint_plan y debe quedar primera: fuerza la lectura
-- por clave primaria (ver «Planes» en el contrato).

WITH cierre AS (
    UPDATE request_logs
    SET    status            = 'success',
           provider          = %(provider)s,
           model             = %(model)s,
           prompt_tokens     = %(prompt_tokens)s,
           completion_tokens = %(completion_tokens)s,
           cost              = %(cost)s,
           attempts          = %(attempts)s,
           latency_ms        = %(latency_ms)s
    WHERE  request_id = %(request_id)s
      AND  status     = 'reserved'
    RETURNING team_id, period, estimated_cost, cost
)
UPDATE team_usage AS u
SET    spent = u.spent - c.estimated_cost + c.cost
FROM   cierre AS c
WHERE  u.team_id = c.team_id
  AND  u.period  = c.period
RETURNING u.spent;
