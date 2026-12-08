/*+ IndexScan(request_logs request_logs_pkey) */
-- Estado de una petición, para resolver un error ambiguo (ver Reintentos).
--
-- Contrato: docs/modelo-datos.md, «Consultar una petición».
-- Texto idéntico al contrato. Parámetros de psycopg con nombre: lo ejecuta la aplicación.
-- La primera línea es un hint de pg_hint_plan y debe quedar primera: fuerza la lectura
-- por clave primaria (ver «Planes» en el contrato).

SELECT status
FROM   request_logs
WHERE  request_id = %(request_id)s;
