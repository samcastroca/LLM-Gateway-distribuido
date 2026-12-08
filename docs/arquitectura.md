# Arquitectura

> Documento vivo. Lo amplía el issue #21 con los diagramas de flujo y distribución de datos;
> cualquier PR que cambie un componente o el flujo lo actualiza.

## Componentes

| Componente | Función | Responsable |
|---|---|---|
| Aplicaciones cliente | Simulan los consumidores; cada equipo usa su propia API key. | — |
| Nginx | Reparte las peticiones entre las instancias del gateway. | Sam |
| Gateway (×2) | FastAPI sin estado: autentica, reserva presupuesto, enruta, registra. | Sam |
| HAProxy | Punto único de entrada a la base; saca de rotación al nodo caído. | Luis |
| YugabyteDB (3 nodos, RF3) | Equipos, claves, presupuestos, consumo y registros. | Luis |
| Proveedores | Ollama (local), Gemini (nube, endpoint compatible con OpenAI), mock (carga). | Sam |
| Dashboard | Streamlit: gasto por equipo, peticiones, latencia y estado del clúster. | Sam (consultas: Luis) |

## Flujo de una petición

```mermaid
sequenceDiagram
    participant App
    participant Nginx
    participant GW as Gateway
    participant DB as YugabyteDB (vía HAProxy)
    participant LLM as Proveedor
    App->>Nginx: POST /v1/chat/completions (Bearer key)
    Nginx->>GW: a cualquier instancia
    GW->>DB: buscar sha256(key) en api_keys
    GW->>DB: reserva en una sentencia: UPDATE team_usage ... WHERE spent + est <= budget, y log en reserved
    alt 0 filas
        GW->>DB: log rejected_budget
        GW-->>App: 429 presupuesto insuficiente
    end
    GW->>LLM: petición (si falla, siguiente proveedor)
    alt todos fallan
        GW->>DB: liberar: log provider_error y spent menos lo estimado
        GW-->>App: 502
    end
    GW->>DB: transacción de cierre: log success, ajuste de spent, INSERT request_payloads
    GW-->>App: respuesta formato OpenAI
```

## Comportamiento ante fallos

| Falla | Qué pasa | Qué hace el gateway |
|---|---|---|
| Cae 1 nodo | Cada tablet conserva 2 de 3 réplicas (mayoría Raft); los líderes del nodo caído se reeligen en segundos. HAProxy lo marca DOWN en ~3 s y deja de enviarle conexiones. Las transacciones que tocan varios tablets (reserva, cierre) se detienen entre 15 y 18 s, hasta que se mueven los líderes de los tablets de transacciones ([medido en #11](modelo-datos.md#errores-que-el-gateway-reintenta-13)). El dashboard lo muestra `sin respuesta` al instante y `caído` a los 60 s, cuando el master lo da por muerto ([#15](modelo-datos.md#consultas-del-dashboard-15)). | Reintenta cada paso como unidad completa, con espera de 50 ms a 1 s, hasta `DB_RETRY_DEADLINE` (30 s); si se acaba el plazo, 503. Con tráfico, las peticiones en curso tardaron hasta ~21 s y ninguna falló (medido en #13). |
| Vuelve el nodo | Conserva sus datos por su volumen y se pone al día: HAProxy lo marca UP en ~4.5 s y queda sincronizado (sin tablets sub-replicadas y con líderes) en ~5 s ([medido en #18](pruebas.md#fallos-de-nodos-18)). Durante ~10 s hay menos peticiones por segundo, mientras los líderes vuelven a repartirse. | Nada. |
| Caen 2 nodos | Se pierde la mayoría: no hay escrituras. El nodo que queda tampoco completa conexiones YSQL, así que HAProxy marca los tres DOWN y cierra al instante las conexiones nuevas. | Fail closed: reintenta hasta el plazo y responde 503 `database_unavailable` (29.5 s; `/health`, 503 en 4 s), sin cobrar ni registrar ([medido en #18](pruebas.md#fallos-de-nodos-18)). Al volver los nodos, el clúster queda sano en ~30 s. |
| Cae una instancia del gateway | Las peticiones que ya estaba atendiendo terminan si la parada es ordenada (`docker stop`). | Nginx no puede conectar con ella y manda las conexiones nuevas a la otra; la deja fuera 5 s y vuelve a probar. Con tráfico concurrente, cero errores (medido en #14). Un POST que ya llegó a una instancia no se repite en la otra, para no cobrar dos veces. |
| Falla un proveedor | — | Pasa al siguiente proveedor de la cadena. |

## Distribución de los datos

| Esquema | Dónde | Cómo |
|---|---|---|
| Fragmentación horizontal | todas las tablas, en especial `request_logs` | tablets por hash de la PK; los logs por `request_id`, no por equipo |
| Replicación (espejo) | todo el clúster | RF3 con 3 nodos: cada nodo tiene copia completa; líderes repartidos |
| Fragmentación vertical | `request_logs` / `request_payloads` | metadatos ligeros separados de los textos del prompt y la respuesta |

El detalle de tablas y sentencias está en [`modelo-datos.md`](modelo-datos.md).
