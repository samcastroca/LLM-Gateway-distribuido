# 0001 · YugabyteDB con RF3 y prioridad de consistencia (CP)

**Estado:** aceptada

## Contexto
El gateway corre en varias instancias que comparten presupuestos y consumo en tiempo real, y debe
seguir operando si cae un servidor de la base. Exceder un presupuesto es gastar dinero real.

## Decisión
YugabyteDB (SQL distribuido compatible con PostgreSQL, replicación por Raft, transacciones
distribuidas) en 3 nodos con factor de replicación 3. Ante una partición se prioriza la
consistencia: sin mayoría, el gateway rechaza (503) en lugar de aprobar con información
incorrecta.

## Consecuencias
- Tolera la caída de 1 nodo; con 2 caídos no hay escrituras y el sistema falla cerrado.
- La reserva atómica es una sola sentencia condicional sobre una fila, segura con N instancias.
- Unos segundos de reintentos mientras se reeligen los líderes de las tablets afectadas.
