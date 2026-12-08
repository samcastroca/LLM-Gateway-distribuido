# dashboard

Responsable: @samcastroca (consultas SQL: @LuisCastillo04, #15). Panel en Streamlit con el estado
del clúster, el tráfico, la latencia y el gasto por equipo (issue #17). Es la pantalla principal de
la demo: con un nodo apagado se ve el nodo caído, el hueco en el tráfico y la recuperación.

```bash
docker compose up -d --build --wait   # incluido en el sistema completo
```

Abrir <http://localhost:8501> (`DASHBOARD_PORT`). Se conecta a la base por HAProxy (`haproxy:5433`).

## Paneles

Cada panel es un fragmento de Streamlit que se refresca solo (por defecto cada 3 s). Si la base no
responde, muestra un aviso y lo vuelve a intentar en el siguiente refresco: nunca se rompe.

| Panel | Consulta | Qué mirar en la demo |
|---|---|---|
| **Clúster YugabyteDB** | `nodos.sql`, `tablets.sql` | estado de cada nodo: 🟢 `vivo`, 🟠 `sin respuesta` (al instante de apagarlo) y 🔴 `caído` (a los 60 s, cuando el master lo da por muerto); sus líderes pasan a los otros dos |
| **Peticiones** | `errores.sql`, `peticiones.sql` | barras por ventana de 200 / 429 / 502 / sin cerrar / en curso, y éxitos por proveedor. Las ventanas vacías se dibujan: el hueco de la conmutación se ve |
| **Latencia** | `latencia.sql` | p50 y p95 de las exitosas: suben durante la conmutación (reintentos del gateway) y vuelven |
| **Gasto por equipo** | `gasto.sql` | presupuesto, gastado y disponible con el `NUMERIC` exacto de `team_usage`, y % usado |

En la barra lateral: minutos de la ventana, tamaño de cada barra, frecuencia de refresco y filtro por
equipo. Todas las horas están en UTC. Cada gráfico tiene su tabla en un desplegable.

**«Sin cerrar»** son peticiones que siguen en `reserved` después de 120 s: la base no confirmó su
cierre dentro del plazo de reintentos y el gateway respondió 503 (fail closed). No es dinero
perdido: la reserva queda retenida y a la vista (ver `docs/modelo-datos.md`).

## Capturas (demo con `yb-node-2` apagado, issue #17)

| Nodo apagado: «sin respuesta» | Nodo «caído» a los 60 s |
|---|---|
| ![](../docs/img/dashboard/1-nodo-sin-respuesta.png) | ![](../docs/img/dashboard/3-nodo-caido.png) |

| Tráfico durante la caída | Tres caídas y sus recuperaciones |
|---|---|
| ![](../docs/img/dashboard/2-trafico-durante-la-caida.png) | ![](../docs/img/dashboard/4-recuperado.png) |

## API keys (#58)

La página **«API keys»** (menú de la barra lateral) crea, lista y revoca las claves de los equipos,
como `scripts/generar_api_key.py`:

- **Desactivada** si `DASHBOARD_ADMIN_PASSWORD` está vacía (por defecto). Para activarla, ponerla en
  `.env` y `docker compose up -d --wait dashboard`. Las gráficas de «Monitoreo» no piden contraseña.
- **Crear**: se elige el equipo y la clave se muestra **una sola vez**, con un ejemplo de uso; en la
  base queda solo su SHA-256 y el prefijo (`sk-gw-` + 8 caracteres).
- **Listar**: equipo, prefijo, estado y fechas. Nunca la clave.
- **Revocar**: se elige una clave activa y se confirma; el gateway la rechaza (401) desde la
  siguiente petición.

Las sentencias están en `db/queries/claves/` ([contrato](../docs/modelo-datos.md#administración-de-api-keys-58)).

## Código

| Archivo | Qué hace |
|---|---|
| `data.py` | carga `db/queries/dashboard/*.sql` (la única fuente del SQL) y ejecuta cada consulta con una conexión corta; un error de base → `DatabaseUnavailable` |
| `app.py` | el enrutador (`st.navigation`): las páginas «Monitoreo» y «API keys» |
| `claves.py` | crear, listar y revocar claves con `db/queries/claves/*.sql`, y la comprobación de la contraseña; sin Streamlit |
| `app_pages/claves.py` | la página «API keys» |
| `app_pages/monitoreo.py` | la página de monitoreo: un fragmento por panel, gráficos Altair con la paleta validada (estados con su color reservado y etiqueta; proveedores en orden fijo) |
| `.streamlit/config.toml` | tema claro (la paleta está validada contra la superficie clara) y barra sin menú de despliegue |

psycopg síncrono: Streamlit no es asíncrono, así que el dashboard también corre directo en Windows.

## Desarrollo

```bash
uv sync
uv run pytest                                  # unitarios y la app con AppTest (sin base)
DASHBOARD_TEST_DB_PORT=15433 uv run pytest     # también contra el clúster: el gasto = team_usage
uv run ruff check . && uv run ruff format --check .
DB_PORT=15433 uv run streamlit run app.py      # local contra el clúster (HAProxy en el host)
```
