# loadtest

Responsable: @samcastroca. Prueba de carga con [Locust](https://locust.io) contra el proveedor
simulado, el escenario del informe §9 (issue #20). Resultados en
[`docs/pruebas.md`](../docs/pruebas.md#carga-con-un-nodo-apagado-20).

## Un comando

Con el sistema completo levantado (`docker compose up -d --build --wait`), desde `loadtest/`:

```bash
uv run escenario.py                          # equipo de US$1, 8 usuarios, 120 s, yb-node-2 apagado de t=40 a t=80
uv run escenario.py --equipo marketing       # otro equipo del seed
uv run escenario.py --sin-fallo              # solo la línea base, sin apagar nada
uv run escenario.py --help                   # usuarios, duración, nodo, tiempos, salida
```

Qué hace:

1. Crea una API key del equipo con `scripts/generar_api_key.py`.
2. Corre Locust sin interfaz contra Nginx (`localhost:8080`), alias `mock`. Cada usuario pide sin
   pausa; el 200 y el 429 son resultados esperados, un 5xx o una petición sin respuesta es un fallo.
   `--stop-timeout 120` deja terminar las peticiones en vuelo al acabar (si no, la base tendría
   `success` que el cliente nunca vio).
3. Apaga el nodo y lo enciende a los segundos indicados, y espera a que su healthcheck vuelva a
   `healthy`.
4. Calcula la latencia por fase (antes, durante y después del apagado), el tiempo de recuperación y
   el tramo más largo sin respuestas (`analisis.py`).
5. Corre `scripts/verificar_integridad.py --respuestas` con el CSV de la corrida, acotado a la ventana
   exacta de la corrida (`--desde`/`--hasta`): con el margen por defecto de 60 s, una corrida anterior
   del mismo equipo hecha poco antes sumaría sus éxitos a los de esta.
6. Revoca la clave, también si algo falló.

Sale con `0` si no hubo fallos y la integridad dio TODO OK, y con `1` si no.

## Resultados

En `results/<fecha>/` (no se versiona):

| Archivo | Contenido |
|---|---|
| `resumen.md` | el resumen listo para `docs/pruebas.md` |
| `resumen.json` | lo mismo, en datos |
| `respuestas.csv` | una fila por petición: `request_id` (`X-Request-Id`), `status` (0 sin respuesta), `inicio`, `latencia_ms`, `instancia` (`X-Gateway-Instance`) |
| `locust_*.csv` | las estadísticas de Locust |

**Tiempo de recuperación**: desde el `docker stop` hasta el primer segundo a partir del cual hay
respuestas exitosas en 5 segundos seguidos con p95 ≤ 1.5 × el p95 de antes (y al menos 100 ms más).
Un segundo sin respuestas nunca cuenta como recuperado.

## Cuántos usuarios

Por defecto, 8. Todo el tráfico va a un mismo equipo, y todas sus reservas compiten por la misma fila
de `team_usage` (la que impide el sobregasto). Con 20 o más a la vez, el rendimiento de ese equipo cae
(medido: 8 usuarios ≈ 27 peticiones/s; 20 ≈ 6/s) aunque no hay fallos ni sobregasto. Ver
[`docs/pruebas.md`](../docs/pruebas.md#concurrencia-sobre-un-mismo-equipo).

El equipo de US$1 queda sin saldo tras una corrida (eso es lo que muestra el escenario). Para
repetirla con saldo, otro equipo (`--equipo marketing`) o el procedimiento de `db/README.md`.

## Locust a mano

```bash
API_KEY=sk-gw-... uv run locust -f locustfile.py --host http://localhost:8080   # interfaz en :8089
```

## Desarrollo

```bash
uv run pytest                                      # análisis con datos sintéticos
uv run ruff check . && uv run ruff format --check .
```
