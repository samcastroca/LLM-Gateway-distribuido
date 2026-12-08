/*+ IndexScan(api_keys api_keys_pkey) */
-- Paso 1. Autenticación: 0 filas -> 401.
--
-- Contrato: docs/modelo-datos.md, «1. Autenticación».
-- Texto idéntico al contrato. Parámetros de psycopg con nombre: lo ejecuta la aplicación.
-- La primera línea es un hint de pg_hint_plan y debe quedar primera: fuerza la lectura
-- por clave primaria (ver «Planes» en el contrato).

SELECT team_id
FROM   api_keys
WHERE  key_hash = %(key_hash)s
  AND  status   = 'active';
