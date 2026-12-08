# ejemplos

Responsable: @samcastroca. Pruebas a mano del gateway con LangChain (#64): ver cómo frena el
presupuesto y cómo sigue respondiendo con nodos apagados. Necesitan el sistema levantado (ver el
[README](../README.md#cómo-levantarlo-desde-cero)) y [uv](https://docs.astral.sh/uv/); el script
instala sus dependencias solo.

## 1. Crear una API key

```bash
export API_KEY=$(uv run --directory scripts generar_api_key.py crear herramientas-internas)
```

`herramientas-internas` tiene **US$1** al mes: es el equipo para ver frenar el presupuesto. También
se puede crear desde el dashboard, en la página «API keys» (con `DASHBOARD_ADMIN_PASSWORD`).

## 2. Probar el presupuesto

```bash
uv run ejemplos/prueba_langchain.py            # mock, 8 peticiones a la vez, hasta Ctrl+C
```

Cada segundo imprime cuántas peticiones respondieron `200`, `429` (presupuesto agotado) y `503` (la
base sin quórum), con la latencia. Con el mock, el dólar se agota en uno o dos minutos: desde ahí todo
es 429 y el script se detiene solo. En el dashboard (<http://localhost:8501>, «Gasto por equipo») el
gasto queda **por debajo de US$1**: el gateway reserva antes de llamar al proveedor y rechaza la
reserva que ya no cabe.

Para confirmarlo en la base, después de la prueba:

```bash
uv run --directory scripts verificar_integridad.py      # sin sobregasto, gasto = suma de costos
```

Otras opciones: `--modelo gemini|ollama|chat-default` (modelos reales: más lentos y casi gratis),
`--concurrencia N`, `--segundos N`, `--max-tokens N` (cuánto se reserva por petición) y `--agente`
(una pregunta con una herramienta: el ciclo completo de un agente).

## 3. Apagar nodos mientras corre

Con el script corriendo en una terminal (mejor con un equipo de más presupuesto, para que dure:
`crear marketing`), en otra:

| Qué | Comando | Qué se ve |
|---|---|---|
| Apagar un nodo | `docker stop yb-node-2` | ~15 s sin respuestas (las peticiones esperan, no fallan) mientras Raft elige líderes nuevos; después vuelve el ritmo normal **con el nodo apagado**. En el dashboard, el nodo pasa a «sin respuesta» y a los 60 s a «caído» |
| Encenderlo | `docker start yb-node-2` | en ~10 s vuelve a «vivo», se pone al día y recupera líderes |
| Apagar dos nodos | `docker stop yb-node-2 yb-node-3` | sin mayoría no hay escrituras: tras ~60 s de reintentos el gateway responde **503** (falla cerrado: no cobra ni registra) |
| Encender los dos | `docker start yb-node-2 yb-node-3` | vuelven las respuestas 200 |
| Apagar una instancia del gateway | `docker stop gateway-1` | Nginx manda todo a `gateway-2`; el cliente no nota nada |

Para ver el estado: `docker compose ps`, el dashboard, o las estadísticas de HAProxy en
<http://localhost:8404> (qué nodos recibe como sanos). Al terminar, `docker start` de lo que se haya
apagado (o `docker compose up -d --wait`) y de nuevo `verificar_integridad.py`: aunque se hayan caído
nodos, no debe haber sobregasto ni registros perdidos.

Después de apagar **dos** nodos con tráfico, la verificación puede fallar en «sin reservas
colgadas». Son peticiones que ya habían reservado cuando se perdió la mayoría y no pudieron cerrarse:
el cliente recibió 503 y la reserva quedó retenida en `reserved`, a la vista (ver «Qué se registra» en
el [contrato](../docs/contrato-api.md#qué-se-registra)). Es dinero apartado, no gastado: el resto de
las verificaciones (sin sobregasto, gasto = costos + reservas abiertas) siguen pasando.

Para la prueba automática del mismo escenario, con medición de latencia e integridad, ver
[`loadtest/`](../loadtest/README.md).
