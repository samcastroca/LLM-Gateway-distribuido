# Registro de decisiones de arquitectura (ADR)

Una decisión de diseño nueva, o un desvío del informe, queda en un archivo `NNNN-titulo.md` con
este formato: **Estado** (propuesta / aceptada / reemplazada por NNNN), **Contexto**, **Decisión**
y **Consecuencias**. Un ADR aceptado no se edita: se reemplaza con uno nuevo.

| ADR | Decisión |
|---|---|
| [0001](0001-yugabytedb-cp.md) | YugabyteDB con RF3 y prioridad de consistencia (CP) |
| [0002](0002-yb-un-nodo-en-desarrollo.md) | Un nodo de YugabyteDB en desarrollo en lugar de PostgreSQL |
| [0003](0003-uv.md) | uv con un `pyproject.toml` por servicio |
| [0004](0004-reserva-con-registro.md) | La reserva registra la petición en la misma sentencia |
| [0005](0005-cache-de-respuestas.md) | Caché de respuestas en la base, apagada por defecto, sin cobrar los aciertos |
