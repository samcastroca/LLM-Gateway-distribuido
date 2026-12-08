/*+ IndexScan(teams teams_pkey) */
-- Paso 2b. Abre el mes del equipo si aún no existe. Idempotente.
--
-- Contrato: docs/modelo-datos.md, «2b. Abrir el período».
-- Texto idéntico al contrato. Parámetros de psycopg con nombre: lo ejecuta la aplicación.
-- La primera línea es un hint de pg_hint_plan y debe quedar primera: fuerza la lectura
-- por clave primaria (ver «Planes» en el contrato).

INSERT INTO team_usage (team_id, period, budget, spent)
SELECT team_id, %(period)s, monthly_budget, 0
FROM   teams
WHERE  team_id = %(team_id)s
ON CONFLICT (team_id, period) DO NOTHING;
