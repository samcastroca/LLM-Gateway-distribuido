/*+ IndexOnlyScan(request_logs request_logs_created_at_idx) */
-- Dashboard (#15). Devuelve: peticiones por ventana de tiempo, por estado y por proveedor, en los
-- últimos `minutos`. Peticiones por minuto en la última hora: minutos = 60, paso_s = 60.
--
-- Parámetros: minutos (int), paso_s (int), team_id (uuid; NULL = todos los equipos).
-- Columnas:
--   ventana     timestamptz  inicio de la ventana, alineado a paso_s (en UTC)
--   estado      text         status en request_logs
--   http        int          respuesta del gateway: 200, 429 o 502; NULL si sigue en 'reserved'
--   proveedor   text         proveedor que respondió; NULL en los 429 y los 502
--   peticiones  bigint       cantidad
--
-- Solo lee el índice request_logs_created_at_idx (Index Only Scan): ni la tabla ni los textos.
-- La primera línea es un hint de pg_hint_plan y debe quedar primera: sin él, con pocas filas el
-- planificador recorre la tabla entera.

SELECT date_bin(make_interval(secs => %(paso_s)s::int), created_at,
                TIMESTAMPTZ '2000-01-01 00:00:00+00')               AS ventana,
       status                                                       AS estado,
       CASE status WHEN 'success'         THEN 200
                   WHEN 'rejected_budget' THEN 429
                   WHEN 'provider_error'  THEN 502 END              AS http,
       provider                                                     AS proveedor,
       count(*)                                                     AS peticiones
FROM   request_logs
WHERE  created_at >= now() - make_interval(mins => %(minutos)s::int)
  AND  (%(team_id)s::uuid IS NULL OR team_id = %(team_id)s::uuid)
GROUP  BY 1, 2, 3, 4
ORDER  BY 1, 2, 4;
