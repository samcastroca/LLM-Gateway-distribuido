/*+ IndexScan(model_prices model_prices_pkey) */
-- Precio del modelo real, una vez por petición: con él se estima la reserva y se calcula el costo
-- real del cierre, así un cambio de precio a mitad de la petición no rompe la cota superior.
--
-- Contrato: docs/modelo-datos.md, «Precio del modelo».
-- Texto idéntico al contrato. Parámetros de psycopg con nombre: lo ejecuta la aplicación.
-- La primera línea es un hint de pg_hint_plan y debe quedar primera: fuerza la lectura
-- por clave primaria (ver «Planes» en el contrato).

SELECT input_usd_per_mtok, output_usd_per_mtok
FROM   model_prices
WHERE  provider = %(provider)s
  AND  model    = %(model)s;
