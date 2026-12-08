# Sustentación

> La sustentación vale el 50 % de la nota y evalúa explicar el flujo de datos y la arquitectura.
> Ambos integrantes deben dominar el sistema completo. Se completa en la Etapa 6 (#22, #23).

## Guion de la demo en vivo

_Lo escribe #22, siguiendo el escenario de [`pruebas.md`](pruebas.md)._

## Preguntas de ensayo

Cada uno debe poder responder las del frente que **no** desarrolló. Se agregan durante todo el
proyecto, cada vez que una revisión de PR deja una duda.

- ¿Por qué la reserva no puede ser un `SELECT` seguido de un `UPDATE`?
- En el dashboard, ¿qué significa un hueco en las barras de tráfico y por qué la latencia sube justo
  después? ¿Qué son las peticiones «sin cerrar» y por qué no son dinero perdido?
- ¿Qué pasa con una tablet cuyo líder estaba en el nodo que se apagó?
- ¿Por qué el sistema es CP y no AP? ¿Qué ve un cliente cuando caen dos nodos?
- ¿Por qué `request_logs` se fragmenta por `request_id` y no por equipo?
- ¿Qué gana la fragmentación vertical `request_logs` / `request_payloads`?
- ¿Por qué cada tabla declara `SPLIT INTO n TABLETS` y por qué 6 en `request_logs`?
- ¿Por qué el índice de fechas es por rango y no `HASH`, y qué punto caliente crea?
- ¿Qué hace HAProxy que el driver no haga solo?
- ¿Cuánto tarda HAProxy en sacar de rotación un nodo apagado y de qué parámetros depende?
- ¿Por qué estimar la entrada en bytes y reenviar siempre el límite de salida garantiza que el
  cierre no exceda el presupuesto?
- ¿Por qué el 429 lleva `x-should-retry: false` y el 503 `true`?
- ¿Qué es un commit ambiguo y por qué la reserva deja el log en `reserved` en la misma sentencia?
- ¿Por qué `budget` vive en `team_usage` y no solo en `teams`?
- ¿Por qué `request_logs` no tiene clave foránea a `teams`?
- ¿Por qué el dinero lleva 12 decimales y los precios van por millón de tokens?
- ¿Por qué basta SHA-256 sin sal para las API keys, si para contraseñas se usa bcrypt?
- ¿Qué pasa si un precio cambia entre la reserva y el cierre de una petición?
- ¿Por qué un equipo procesa menos peticiones por segundo con 20 conexiones que con 2, y qué
  hace el gateway al respecto?
- ¿Por qué las sentencias llevan un hint de pg_hint_plan, si la PK ya tiene índice?
- ¿Qué errores devuelve la base cuando se apaga un nodo, y por qué es seguro reintentar
  incluso un `XX000`?
- ¿Cuánto se detienen las escrituras al apagar un nodo y por qué tardan más que una
  escritura suelta?
- ¿Cómo se demuestra que el cierre es atómico?
- ¿Por qué las series del dashboard leen solo el índice de fechas y nunca `request_payloads`?
- ¿Cuánto tarda el dashboard en mostrar un nodo apagado, y por qué pasa primero por
  «sin respuesta» y después por «caído»?
- ¿Por qué el dashboard no puede contar los 503 en la base?
- ¿Cómo demuestra la verificación de integridad que no se perdió ningún registro, petición por
  petición?
- ¿Por qué una prueba de Locust cortada por tiempo deja más `success` en la base que respuestas
  200 en el cliente?
- ¿Qué es una reserva colgada, por qué no es dinero perdido y qué la evita?
- ¿Cómo sabe la prueba de fallos que un nodo quedó sincronizado, y no solo encendido?
- Con dos nodos caídos, ¿por qué `/health` responde 503 en 4 s y una petición tarda ~60 s?
- ¿Por qué el plazo de reintentos es de 60 s si la pausa de escrituras suele durar 15 s? ¿Qué pasa
  con una petición si el plazo se agota en el cierre?

## Registro de ensayos

| Fecha | Quién explicó qué | Dudas que quedaron |
|---|---|---|
| | | |
