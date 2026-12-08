# Modelo de datos (contrato entre frentes)

> **Estado: borrador.** Lo completa el issue #1 (@LuisCastillo04) y lo aprueba @samcastroca.
> Después de aprobado, todo cambio de tabla, columna o sentencia pasa primero por este archivo.

## Tablas

Base tomada del informe (§7). El issue #1 fija columnas, tipos, PK, estrategia de sharding y
restricciones de cada una.

| Tabla | Contenido | PK y sharding (a definir en #1) |
|---|---|---|
| `teams` | id, nombre, presupuesto mensual | |
| `api_keys` | hash SHA-256 de la clave, equipo, estado (activa/revocada) | |
| `team_usage` | equipo, período, gasto acumulado — tabla crítica | |
| `model_prices` | precio por token de entrada y de salida por modelo | |
| `request_logs` | equipo, modelo, proveedor, tokens, costo, latencia, estado, fecha | hash por `request_id` |
| `request_payloads` | prompt y respuesta, mismo `request_id` | hash por `request_id` |

## Sentencias críticas

### Reserva atómica (informe §5.2, paso 3)

```sql
UPDATE team_usage
SET    spent = spent + :costo_estimado
WHERE  team_id = :equipo
  AND  period  = :periodo
  AND  spent + :costo_estimado <= budget
RETURNING spent;
```

Cero filas → presupuesto insuficiente → 429. (Dónde vive `budget` —en `team_usage` o en `teams`—
lo decide #1.)

### Cierre (paso 5)

Una sola transacción: ajustar `spent` con `costo_real - costo_estimado`, insertar en
`request_logs` e insertar en `request_payloads`. Lo especifica #1 y lo implementa #11.

### Liberación

Si todos los proveedores fallan: `spent = spent - :costo_estimado` y log con estado de error.
