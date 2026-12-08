-- Administración de claves (#58): todas las claves emitidas, la más nueva primero. Nunca la clave:
-- solo su prefijo no secreto. key_hash sirve para revocar sin ambigüedad; no se muestra.
--
-- Contrato: docs/modelo-datos.md, «Administración de API keys».
-- Recorre api_keys completa a propósito: una fila por clave emitida.

SELECT k.key_hash, t.name AS equipo, k.key_prefix AS prefijo, k.status AS estado,
       k.created_at AS creada, k.revoked_at AS revocada
FROM   api_keys k
JOIN   teams t USING (team_id)
ORDER  BY k.created_at DESC;
