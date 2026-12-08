-- Paso 2c. Registra el rechazo por presupuesto (429). Un 23505 en un reintento: ya estaba.
--
-- Contrato: docs/modelo-datos.md, «2c. Rechazo por presupuesto (429)».
-- Texto idéntico al contrato. Parámetros de psycopg con nombre: lo ejecuta la aplicación.

INSERT INTO request_logs (request_id, team_id, period, model_alias, status,
                          estimated_cost, latency_ms)
VALUES (%(request_id)s, %(team_id)s, %(period)s, %(model_alias)s, 'rejected_budget',
        %(estimated_cost)s, %(latency_ms)s);
