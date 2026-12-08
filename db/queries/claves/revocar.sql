/*+ IndexScan(api_keys api_keys_pkey) */
-- Administración de claves (#58): revoca una clave activa. 0 filas: ya estaba revocada.
--
-- Contrato: docs/modelo-datos.md, «Administración de API keys».
-- La primera línea es un hint de pg_hint_plan y debe quedar primera: lectura por clave primaria.

UPDATE api_keys
SET    status = 'revoked', revoked_at = now()
WHERE  key_hash = %(key_hash)s
  AND  status   = 'active'
RETURNING key_prefix;
