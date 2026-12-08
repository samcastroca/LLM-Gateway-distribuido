-- Administración de claves (#58): los equipos a los que se les puede crear una clave.
--
-- Contrato: docs/modelo-datos.md, «Administración de API keys».
-- Recorre teams completa a propósito: una fila por equipo.

SELECT team_id, name AS equipo
FROM   teams
ORDER  BY name;
