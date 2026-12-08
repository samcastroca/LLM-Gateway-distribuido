# 0004 · La reserva registra la petición en la misma sentencia

**Estado:** aceptada

## Contexto
El informe (§5.2, figura 2) reserva el presupuesto con un único `UPDATE` condicional sobre
`team_usage` y registra la petición recién en la transacción de cierre.

En la demo se apaga `yb-node-2` con tráfico en curso. Una conexión puede cortarse después de que
el `UPDATE` se confirmó y antes de que su respuesta llegue al gateway: es un **commit ambiguo**. Con
el diseño del informe, el gateway no puede saber si la reserva ocurrió. Si reintenta, cobra dos
veces; si no reintenta, la reserva queda retenida sin ningún registro. En ningún caso hay
sobregasto, pero `spent` deja de cuadrar con los registros, y la verificación de integridad (#19)
no puede distinguir una reserva colgada de un error de contabilidad.

## Decisión
La reserva sigue siendo una sola sentencia condicional: el mismo `UPDATE` del informe, dentro de
un CTE que en la misma sentencia inserta la fila de `request_logs` con estado `reserved` y el
`request_id` de la petición. El cierre pasa esa fila a `success` y la liberación a
`provider_error`, solo si sigue en `reserved`. Ambos ajustan `spent` con la estimación guardada en
la fila. Las sentencias están en [`modelo-datos.md`](../modelo-datos.md).

## Consecuencias
- Reintentar es seguro. Una reserva repetida choca con la PK `request_id` (`23505`), y el cierre o
  la liberación repetidos no encuentran la fila en `reserved` (0 filas). Tras un error ambiguo, el
  gateway averigua qué pasó leyendo su `request_id`.
- Toda reserva no cerrada queda a la vista, y siempre se cumple
  `spent = Σ cost (success) + Σ estimated_cost (reserved)`.
- La reserva deja de ser una transacción de una sola fila y pasa a ser distribuida, porque
  `team_usage` y `request_logs` están en tablets distintos. Eso suma algo de latencia por petición
  y mantiene bloqueada un poco más la fila del equipo.
- `request_logs` se escribe dos veces por petición exitosa: el `INSERT` en la reserva y el
  `UPDATE` en el cierre.
