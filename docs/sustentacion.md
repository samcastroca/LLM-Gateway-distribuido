# Sustentación

> La sustentación vale el 50 % de la nota y evalúa explicar el flujo de datos y la arquitectura.
> Ambos integrantes deben dominar el sistema completo. Se completa en la Etapa 6 (#22, #23).

## Guion de la demo en vivo

El escenario del informe §9 en unos 6 minutos. Lo corre un integrante y el otro narra con el
dashboard en pantalla. **Video de respaldo:**
[`demo-llm-gateway.mp4`](https://github.com/samcastroca/congenial-octo-guacamole/releases/download/demo-2026-12-08/demo-llm-gateway.mp4)
(release [`demo-2026-12-08`](https://github.com/samcastroca/congenial-octo-guacamole/releases/tag/demo-2026-12-08)).

### Antes de la sustentación (30 min antes)

La demo gasta el presupuesto de US$1 de `herramientas-internas`, así que se empieza desde cero
(~3 min). Desde la raíz del repo:

```bash
docker compose down -v                       # borra los datos de pruebas anteriores
docker compose up -d --build --wait          # 3 nodos, HAProxy, dos gateways, Nginx, dashboard
docker exec yb-node-1 bin/ysqlsh -h yb-node-1 -v ON_ERROR_STOP=1 -f db/schema.sql
docker exec yb-node-1 bin/ysqlsh -h yb-node-1 -v ON_ERROR_STOP=1 -f db/seed.sql
ollama serve                                 # en otra terminal, si no está corriendo
```

Comprobar:

- [ ] `docker compose ps`: todo `healthy`.
- [ ] <http://localhost:8501>: los tres nodos en 🟢 `vivo`; gasto de `herramientas-internas` en US$ 0.
- [ ] Una petición a Ollama para cargar el modelo (la primera tarda hasta un minuto):
      `export API_KEY=$(uv run --directory scripts generar_api_key.py crear soporte)` y el comando del
      paso 5.
- [ ] Pestañas abiertas: dashboard, <http://localhost:8404> (HAProxy) y <http://localhost:7000>
      (master de YugabyteDB). Una terminal en `loadtest/`.
- [ ] El video de respaldo descargado en la máquina.

### Los 5 pasos (informe §9)

**Arranque (narrar mientras):** en `loadtest/`, `uv run escenario.py`. Ese comando crea una clave de
`herramientas-internas`, lanza la carga y apaga y enciende `yb-node-2` solo, a los 40 y 80 s.

| # | Momento | Qué se ve en el dashboard | Qué decir |
|---|---|---|---|
| 1 | t = 0–40 s | barras verdes (200) en las dos instancias; latencia estable; el gasto de `herramientas-internas` sube | Locust manda peticiones sin pausa por Nginx a `gateway-1` y `gateway-2`. Cada una reserva su costo con una sola sentencia condicional sobre `team_usage` antes de llamar al proveedor (reserva atómica, ADR 0004) |
| 2 | t = 40 s: `docker stop yb-node-2` | durante ~15 s los paneles avisan «la base no responde» y no hay barras; después, `yb-node-2` en 🟠 `sin respuesta` con 0 líderes, y los otros dos con más | se perdió un nodo de tres: cada tablet conserva 2 réplicas (mayoría Raft) y elige líder en el resto. La pausa es la reubicación de los líderes de los tablets de transacciones. El gateway no responde 503: reintenta hasta 60 s |
| 3 | t ≈ 55 s en adelante | vuelven las barras con el nodo **todavía apagado**; la latencia sube un momento y vuelve a la base | disponibilidad con un nodo caído. Ninguna petición falló: las que estaban en vuelo esperaron y se cerraron. Si el presupuesto se agota, aparecen barras amarillas (429): el gateway rechaza sin llamar al proveedor |
| 4 | t = 80 s: `docker start yb-node-2` | `yb-node-2` vuelve a 🟢 `vivo` y recupera líderes | el nodo conserva sus datos en su volumen y se pone al día; el master le devuelve líderes |
| 5 | al terminar | en «Éxitos por proveedor», una barra de `ollama` (y de `gemini`) | petición real de punta a punta (comando abajo) |

Al terminar, `escenario.py` imprime el resumen: peticiones por código, recuperación y la
**verificación de integridad**. Mostrar las líneas `spent <= budget` (sin sobregasto) y
`éxitos en la base = respuestas 200` (sin pérdida de datos): son la respuesta a la pregunta problema.

**Paso 5, petición real con Ollama** (con la clave de `soporte` creada antes):

```bash
uv run --no-project --with openai python -c "
import os; from openai import OpenAI
c = OpenAI(base_url='http://localhost:8080/v1', api_key=os.environ['API_KEY'])
r = c.chat.completions.create(model='ollama', messages=[{'role': 'user', 'content': 'Responde en español, en una frase: ¿qué es Raft?'}], max_tokens=80)
print(r.model, r.choices[0].message.content, r.usage)"
```

Con `model='chat-default'` responde Gemini (si hay `GEMINI_API_KEY`), y si falla, Ollama o el mock.

### Plan B

| Si falla | Qué hacer |
|---|---|
| el clúster no queda `healthy` o la máquina va lenta | mostrar el video de respaldo y narrar con la misma tabla |
| Ollama no responde o tarda | `model='chat-default'` (Gemini) o `model='mock'`; explicar la conmutación con el registro (`attempts`) |
| el dashboard no carga | `escenario.py` imprime todo el resumen; mostrar `docs/pruebas.md` y las capturas de `docs/img/dashboard/` |
| `herramientas-internas` ya no tiene saldo | `uv run escenario.py --equipo marketing` |
| se cae el wifi (Gemini) | nada: Gemini es el primer eslabón de `chat-default` y la cadena pasa a Ollama |

Los números de referencia para comparar están en [`pruebas.md`](pruebas.md): recuperación de 14–18 s,
0 fallos, integridad TODO OK.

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
