/*+ IndexScan(team_usage team_usage_pkey) */
-- Paso 2. Reserva atómica (ADR 0004): descuenta la estimación solo si cabe en el presupuesto y,
-- en la misma sentencia, registra la petición en 'reserved'. 1 fila -> reservada; 0 filas ->
-- open_period.sql y repetir una vez; si vuelve a dar 0 -> reject.sql y 429.
--
-- Contrato: docs/modelo-datos.md, «2. Reserva atómica».
-- Texto idéntico al contrato. Parámetros de psycopg con nombre: lo ejecuta la aplicación.
-- La primera línea es un hint de pg_hint_plan y debe quedar primera: fuerza la lectura
-- por clave primaria (ver «Planes» en el contrato).

WITH reserva AS (
    UPDATE team_usage
    SET    spent = spent + %(estimated_cost)s
    WHERE  team_id = %(team_id)s
      AND  period  = %(period)s
      AND  spent + %(estimated_cost)s <= budget
    RETURNING team_id, period
)
INSERT INTO request_logs (request_id, team_id, period, model_alias, status, estimated_cost)
SELECT %(request_id)s, team_id, period, %(model_alias)s, 'reserved', %(estimated_cost)s
FROM   reserva
RETURNING request_id;
