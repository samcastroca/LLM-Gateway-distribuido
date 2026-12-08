/*+ IndexScan(request_logs request_logs_pkey) NestLoop(l u) IndexScan(u team_usage_pkey) */
-- Paso 4b. Liberación (502): todos los proveedores fallaron; devuelve la reserva.
-- 0 filas: ya estaba liberada o cerrada.
--
-- Contrato: docs/modelo-datos.md, «4b. Liberación (502): una sentencia».
-- Texto idéntico al contrato. Parámetros de psycopg con nombre: lo ejecuta la aplicación.
-- La primera línea es un hint de pg_hint_plan y debe quedar primera: fuerza la lectura
-- por clave primaria (ver «Planes» en el contrato).

WITH liberacion AS (
    UPDATE request_logs
    SET    status     = 'provider_error',
           attempts   = %(attempts)s,
           latency_ms = %(latency_ms)s,
           error      = %(error)s
    WHERE  request_id = %(request_id)s
      AND  status     = 'reserved'
    RETURNING team_id, period, estimated_cost
)
UPDATE team_usage AS u
SET    spent = u.spent - l.estimated_cost
FROM   liberacion AS l
WHERE  u.team_id = l.team_id
  AND  u.period  = l.period
RETURNING u.spent;
