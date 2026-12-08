-- Paso 4a, sentencia 2 de 2. Los textos, en la misma transacción que settle.sql: si este
-- INSERT falla, la transacción entera se deshace (el log sigue en 'reserved').
--
-- Contrato: docs/modelo-datos.md, «4a. Cierre (200): una transacción».
-- Texto idéntico al contrato. Parámetros de psycopg con nombre: lo ejecuta la aplicación.

INSERT INTO request_payloads (request_id, messages, response)
VALUES (%(request_id)s, %(messages)s, %(response)s);
