-- Dashboard (#15). Devuelve: el gasto de cada equipo en el período frente a su presupuesto, del
-- que más consumió al que menos.
--
-- Parámetros: period (date: primer día del mes en UTC).
-- Columnas:
--   equipo       text            teams.name
--   team_id      uuid
--   presupuesto  numeric(20,12)  budget del período; si el equipo aún no lo abrió, monthly_budget
--   gastado      numeric(20,12)  spent: costo real de las exitosas + reservas abiertas
--   disponible   numeric(20,12)  presupuesto - gastado
--   pct_usado    numeric         gastado sobre presupuesto, en porcentaje con 2 decimales
--
-- Lee teams y team_usage completas a propósito: son una fila por equipo (y mes), así que recorrerlas
-- cuesta lo mismo que leerlas por clave. Sin hint. El dinero sale exacto, en NUMERIC.

SELECT t.name                                            AS equipo,
       t.team_id,
       coalesce(u.budget, t.monthly_budget)              AS presupuesto,
       coalesce(u.spent, 0)                              AS gastado,
       coalesce(u.budget, t.monthly_budget) - coalesce(u.spent, 0)
                                                         AS disponible,
       round(100 * coalesce(u.spent, 0)
                 / nullif(coalesce(u.budget, t.monthly_budget), 0), 2)
                                                         AS pct_usado
FROM   teams t
LEFT   JOIN team_usage u
       ON  u.team_id = t.team_id
       AND u.period  = %(period)s
ORDER  BY pct_usado DESC NULLS LAST, equipo;
