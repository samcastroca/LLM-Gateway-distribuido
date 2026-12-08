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

## Cómo reproducir

_Comandos exactos al cerrar #18–#20._
