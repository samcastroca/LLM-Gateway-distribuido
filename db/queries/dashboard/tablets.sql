-- Dashboard (#15). Devuelve: cada tablet de las tablas e índices de esta base, con el nodo que
-- tiene su líder y los que tienen réplicas. Es el detalle de lideres y replicas en nodos.sql:
-- muestra cómo los líderes se mueven al apagar un nodo y vuelven al encenderlo.
--
-- Parámetros: ninguno.
-- Columnas:
--   tabla       text    tabla o índice
--   tablet_id   text
--   hash_desde  int     inicio del rango de yb_hash_code; NULL en un índice por rango
--   hash_hasta  int     fin del rango (excluido); NULL en un índice por rango
--   lider       text    nodo con el líder; NULL mientras se elige uno
--   replicas    text[]  nodos con una réplica (el líder incluido)
--
-- Lee solo la vista yb_tablet_metadata, que responde al instante aun con un nodo apagado.

SELECT relname                                                   AS tabla,
       tablet_id,
       start_hash_code                                           AS hash_desde,
       end_hash_code                                             AS hash_hasta,
       nullif(split_part(leader, ':', 1), '')                    AS lider,
       (SELECT array_agg(split_part(r, ':', 1) ORDER BY r) FROM unnest(replicas) r)
                                                                 AS replicas
FROM   yb_tablet_metadata
WHERE  db_name = current_database()
ORDER  BY tabla, hash_desde NULLS FIRST, start_range NULLS FIRST;
