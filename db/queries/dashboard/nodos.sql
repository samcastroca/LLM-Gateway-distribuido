-- Dashboard (#15). Devuelve: una fila por nodo del clúster, con su estado y cuántos tablets de
-- esta base lidera y replica.
--
-- Parámetros: ninguno.
-- Columnas:
--   nodo        text     host del nodo (yb-node-1, ...)
--   zona        text     zona de la placement policy; NULL si el master ya no lo lista
--   estado      text     'vivo', 'sin respuesta' o 'caído' (abajo)
--   lideres     bigint   tablets de esta base cuyo líder está en el nodo
--   replicas    bigint   tablets de esta base con una réplica en el nodo
--   conexiones  int      conexiones YSQL abiertas en el nodo; NULL si el master ya no lo lista
--   memoria_mb  numeric  memoria que usa el tserver; NULL si no responde
--   error       text     por qué no responde
--
-- Cómo se ve un nodo apagado (medido con docker stop yb-node-2):
--   - Al instante: sus líderes pasan a los otros dos (lideres = 0) y yb_servers_metrics no lo
--     alcanza: 'sin respuesta'. Mientras tanto, esta consulta tarda unos 5 s, lo que tarda en
--     vencer la llamada a ese nodo.
--   - A los 60 s sin latidos, el master lo declara muerto y yb_servers() deja de listarlo:
--     'caído'. Sigue en la lista porque todavía tiene réplicas de los tablets.
--   - Al encenderlo vuelve a 'vivo' en unos 3 s, y el master le devuelve líderes enseguida.
-- Lee solo funciones y vistas de YugabyteDB, nunca tablas del sistema del gateway.

WITH tablets AS (
    SELECT nullif(split_part(leader, ':', 1), '') AS lider,
           (SELECT array_agg(split_part(r, ':', 1)) FROM unnest(replicas) r) AS en
    FROM   yb_tablet_metadata
    WHERE  db_name = current_database()
),
nodos AS (
    SELECT host AS nodo FROM yb_servers()
    UNION
    SELECT unnest(en) FROM tablets
)
SELECT n.nodo,
       s.zone                                                      AS zona,
       CASE WHEN s.host IS NULL                    THEN 'caído'
            WHEN m.status IS DISTINCT FROM 'OK'    THEN 'sin respuesta'
            ELSE                                        'vivo' END AS estado,
       (SELECT count(*) FROM tablets t WHERE t.lider = n.nodo)     AS lideres,
       (SELECT count(*) FROM tablets t WHERE n.nodo = ANY (t.en))  AS replicas,
       s.num_connections                                           AS conexiones,
       round((m.metrics ->> 'tserver_root_memory_consumption')::numeric / 1048576)
                                                                   AS memoria_mb,
       nullif(m.error, '')                                         AS error
FROM   nodos n
LEFT   JOIN yb_servers() s         ON s.host = n.nodo
LEFT   JOIN yb_servers_metrics m   ON m.uuid = s.uuid
ORDER  BY n.nodo;
