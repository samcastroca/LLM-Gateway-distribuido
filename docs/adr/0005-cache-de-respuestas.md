# 0005 · Caché de respuestas en la base, apagada por defecto, sin cobrar los aciertos

**Estado:** aceptada

## Contexto
El issue #24 (opcional) pide responder sin llamar al proveedor cuando llega una petición idéntica a
una reciente, sin que el gateway deje de ser sin estado. Pide decidir cuánto consume un acierto, con
qué TTL vive una respuesta, y registrarlo con «un estado propio».

Tres restricciones del proyecto pesan en la decisión:
- La prueba de carga y la demo del informe (§9) mandan siempre el mismo mensaje. Con una caché
  siempre activa, casi todo serían aciertos y el presupuesto de US$1 dejaría de frenar.
- La verificación de integridad (#19) y las consultas del dashboard (#15) cuentan los estados de
  `request_logs`: un estado nuevo obliga a cambiar el esquema y las dos herramientas.
- El presupuesto se hace cumplir en la reserva: cualquier camino que la salte rompe el invariante.

## Decisión
- **Dónde vive:** tabla `response_cache` en YugabyteDB, PK `(cache_key HASH)`, compartida por las
  dos instancias. `cache_key` es el SHA-256 de la petición normalizada: **equipo**, alias, mensajes,
  límite de salida, `temperature`, `top_p` y `stop`. Con el equipo en la clave, un equipo nunca
  recibe una respuesta generada para otro.
- **Cuándo se usa:** solo con `CACHE_TTL_S > 0`. Por defecto vale 0 y la caché está apagada; la
  demo y las pruebas no cambian. El TTL es ese mismo número de segundos: una respuesta guardada
  deja de servirse al vencer (la lectura filtra `expires_at > now()`), y la siguiente escritura de
  la clave la reemplaza. No hay borrado periódico.
- **Cuánto cuesta un acierto:** nada (`cost = 0`). No se llamó a ningún proveedor, así que no hubo
  gasto que cobrar.
- **Cómo se registra:** un acierto **pasa igual por la reserva y el cierre**. Queda `success` con
  `provider = 'cache'`, el modelo y los tokens de la respuesta original, `attempts = 0` y su
  payload. No hay un estado nuevo: es un desvío del texto del issue, que pedía uno.
- **Qué se guarda:** solo respuestas de un proveedor real, después de cerrar la petición. Un solo
  intento y sin errores hacia afuera: si la base falla ahí, la petición ya se cobró y registró, y
  solo se pierde un acierto futuro.
- La respuesta lleva la cabecera `X-Gateway-Cache: hit | miss` cuando la caché está encendida.

## Consecuencias
- **Ningún invariante cambia.** Como el acierto reserva, un equipo sin saldo recibe 429 aunque la
  respuesta esté guardada. Siguen valiendo `spent = Σ cost + Σ reservas abiertas`, payload ⇔
  `success` y `cost <= estimated_cost`. La integridad de #19 pasa sin cambios (medido, ver
  [pruebas](../pruebas.md#caché-de-respuestas-24)).
- El dashboard muestra `cache` como un proveedor más, sin cambios en sus consultas.
- **La caché no sube el ritmo de un equipo.** Un acierto escribe igual la fila de presupuesto del
  equipo, que es el punto de serialización (#11), y además suma una lectura por petición. Medido
  con 8 usuarios contra un equipo y el mock de 200 ms: 654 peticiones en 45 s con la caché contra
  792 sin ella, 0 fallos en ambas. Lo que sí ahorra es la llamada al proveedor: con Ollama, una
  petición pasó de 934 ms a 108 ms, y no cobra nada.
- Saltar la reserva en un acierto daría más ritmo, pero dejaría un camino que no pasa por el
  presupuesto ni por el registro. Se descarta.
- Cobrar una fracción del costo original se descarta: sería un dinero sin gasto real detrás.
- Si alguna vez hiciera falta distinguir los aciertos por estado, bastaría con agregar `cache_hit` a
  la restricción de `request_logs` y a las dos herramientas; hoy `provider = 'cache'` ya los separa.
