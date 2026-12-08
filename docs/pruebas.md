# Pruebas de carga y de fallos

> Se llena en la Etapa 5 (issues #18, #19, #20). Los resultados crudos van en `loadtest/results/`
> y `scripts/results/` (no versionados); aquí va el resumen reproducible.

## Escenario (informe §9)

1. Equipo con presupuesto de US$1; cientos de peticiones concurrentes al proveedor mock,
   repartidas entre las dos instancias.
2. A mitad de la prueba: `docker stop yb-node-2`.
3. El tráfico continúa tras unos segundos de reintentos.
4. `docker start yb-node-2`: el nodo se reincorpora.
5. Una petición real con Ollama de punta a punta.

## Criterios de éxito

| Criterio | Verificación | Resultado |
|---|---|---|
| Disponibilidad | el gateway responde con un nodo apagado | |
| Sin sobregasto | gasto final ≤ presupuesto | |
| Sin pérdida de datos | registros = respuestas exitosas | |
| Recuperación | el nodo vuelve y queda sincronizado | |
| Métricas | latencia antes/durante/después y tiempo de recuperación | |

## Verificación de integridad (#19)

[`scripts/verificar_integridad.py`](../scripts/README.md#integridad-verificar_integridadpy-19)
comprueba las reglas de [`modelo-datos.md`](modelo-datos.md#lo-que-comprueba-la-verificación-de-integridad-19).
Con el CSV de respuestas de Locust, además cruza cada respuesta con su registro.

Corridas hasta ahora, siempre con `yb-node-2` apagado a mitad:

| Prueba | Resultado |
|---|---|
| `prueba_concurrencia.py ciclo`: 6 equipos, 60 s, nodo apagado de t=15 a t=40 | **TODO OK**: 3026 `success` = 3026 respuestas 200, y `spent` cuadra exacto |
| gateway (#12) y Locust con 20 usuarios en 75 s, nodo apagado de t=20 a t=45, **sin** `--stop-timeout` | 440 `success` y 422 respuestas 200. Las 18 de diferencia se crearon en los últimos 3 s: Locust cortó a los usuarios con la petición en vuelo |
| la misma prueba, con `--stop-timeout 60` | **682 = 682**; gasto, presupuesto y payloads cuadran. Falla «sin reservas colgadas»: 6 peticiones respondieron 503 en el cierre durante la caída y quedaron en `reserved`, porque el gateway todavía no reintenta (#13) |
| la misma prueba, con `--stop-timeout 60` y los reintentos de #13 | **TODO OK**: 997 peticiones sin un solo error, 997 `success` = 997 respuestas 200 y ninguna reserva colgada. La más lenta tardó 17.7 s, mientras el gateway reintentaba durante la conmutación |

## Cómo reproducir

_Comandos exactos al cerrar #18–#20._ Después de la prueba de carga:

```bash
uv run --directory scripts verificar_integridad.py --respuestas ../loadtest/results/respuestas.csv
```
