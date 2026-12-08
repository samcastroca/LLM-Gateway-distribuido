-- Administración de claves (#58): registra una clave nueva. La clave la genera el dashboard y la
-- muestra una sola vez; aquí llegan solo su SHA-256 y su prefijo, como en generar_api_key.py.
--
-- Contrato: docs/modelo-datos.md, «Administración de API keys».

INSERT INTO api_keys (key_hash, team_id, key_prefix)
VALUES (%(key_hash)s, %(team_id)s, %(key_prefix)s)
RETURNING key_prefix;
