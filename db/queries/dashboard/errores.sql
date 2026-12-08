/*+ IndexOnlyScan(request_logs request_logs_created_at_idx) */
-- Dashboard (#15). Devuelve: cuántas peticiones terminaron en cada respuesta, y la tasa de
-- errores, por ventana de tiempo en los últimos `minutos`.
--
-- Parámetros: minutos (int), paso_s (int), no_cerrada_s (int), team_id (uuid; NULL = todos).
-- Columnas:
--   ventana          timestamptz  inicio de la ventana, alineado a paso_s (en UTC)
--   peticiones       bigint       total registradas
--   http_200         bigint       'success'
--   http_429         bigint       'rejected_budget': sin presupuesto
--   http_502         bigint       'provider_error': fallaron todos los proveedores
--   en_curso         bigint       'reserved' con menos de no_cerrada_s segundos
--   no_cerradas      bigint       'reserved' con no_cerrada_s segundos o más
--   pct_429          numeric      http_429 sobre peticiones, en porcentaje con 2 decimales
--   pct_502          numeric      http_502 sobre peticiones
--   pct_no_cerradas  numeric      no_cerradas sobre peticiones
--
-- El 503 (fail closed) no tiene estado propio, porque la base no responde cuando ocurre:
--   - 503 antes de la reserva: no queda ninguna fila. Solo se ve en las respuestas del gateway.
--   - 503 en el cierre: la fila queda en 'reserved' para siempre, y aparece en no_cerradas
--     junto con las de una instancia que se cayó a mitad de una petición.
-- no_cerrada_s debe superar lo que puede tardar una petición (proveedores y reintentos de la
-- base): 120 da margen.
-- Solo lee el índice request_logs_created_at_idx (Index Only Scan): ni la tabla ni los textos.
-- La primera línea es un hint de pg_hint_plan y debe quedar primera.

SELECT ventana,
       count(*)                                                  AS peticiones,
       count(*) FILTER (WHERE status = 'success')                AS http_200,
       count(*) FILTER (WHERE status = 'rejected_budget')        AS http_429,
       count(*) FILTER (WHERE status = 'provider_error')         AS http_502,
       count(*) FILTER (WHERE status = 'reserved' AND NOT vieja) AS en_curso,
       count(*) FILTER (WHERE status = 'reserved' AND vieja)     AS no_cerradas,
       round(100.0 * count(*) FILTER (WHERE status = 'rejected_budget') / count(*), 2)
                                                                 AS pct_429,
       round(100.0 * count(*) FILTER (WHERE status = 'provider_error') / count(*), 2)
                                                                 AS pct_502,
       round(100.0 * count(*) FILTER (WHERE status = 'reserved' AND vieja) / count(*), 2)
                                                                 AS pct_no_cerradas
FROM (
    SELECT date_bin(make_interval(secs => %(paso_s)s::int), created_at,
                    TIMESTAMPTZ '2000-01-01 00:00:00+00') AS ventana,
           status,
           created_at < now() - make_interval(secs => %(no_cerrada_s)s::int) AS vieja
    FROM   request_logs
    WHERE  created_at >= now() - make_interval(mins => %(minutos)s::int)
      AND  (%(team_id)s::uuid IS NULL OR team_id = %(team_id)s::uuid)
) registradas
GROUP  BY ventana
ORDER  BY ventana;
