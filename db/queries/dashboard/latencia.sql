/*+ IndexOnlyScan(request_logs request_logs_created_at_idx) */
-- Dashboard (#15). Devuelve: latencia p50 y p95 de las peticiones exitosas por ventana de tiempo,
-- por proveedor y de todos juntos (proveedor NULL), en los últimos `minutos`.
--
-- Parámetros: minutos (int), paso_s (int), team_id (uuid; NULL = todos los equipos).
-- Columnas:
--   ventana     timestamptz  inicio de la ventana, alineado a paso_s (en UTC)
--   proveedor   text         proveedor que respondió; NULL = todos los proveedores de la ventana
--   peticiones  bigint       peticiones exitosas en la ventana
--   p50_ms      int          mediana de latency_ms (latencia total en el gateway)
--   p95_ms      int          percentil 95 de latency_ms
--
-- Solo las 'success': la latencia de un 429 es la de la base, no la de un modelo. Los percentiles
-- son continuos (percentile_cont), redondeados al milisegundo.
-- Solo lee el índice request_logs_created_at_idx (Index Only Scan): ni la tabla ni los textos.
-- La primera línea es un hint de pg_hint_plan y debe quedar primera.

SELECT ventana,
       proveedor,
       count(*)                                                          AS peticiones,
       round(percentile_cont(0.50) WITHIN GROUP (ORDER BY latency_ms))::int AS p50_ms,
       round(percentile_cont(0.95) WITHIN GROUP (ORDER BY latency_ms))::int AS p95_ms
FROM (
    SELECT date_bin(make_interval(secs => %(paso_s)s::int), created_at,
                    TIMESTAMPTZ '2000-01-01 00:00:00+00') AS ventana,
           provider                                        AS proveedor,
           latency_ms
    FROM   request_logs
    WHERE  created_at >= now() - make_interval(mins => %(minutos)s::int)
      AND  status = 'success'
      AND  (%(team_id)s::uuid IS NULL OR team_id = %(team_id)s::uuid)
) exitosas
GROUP  BY GROUPING SETS ((ventana, proveedor), (ventana))
ORDER  BY ventana, proveedor NULLS FIRST;
