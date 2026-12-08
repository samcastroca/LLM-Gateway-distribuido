"""Dashboard del LLM Gateway (issue #17): estado del clúster, tráfico, latencia y gasto.

Todas las cifras salen de las consultas de db/queries/dashboard/ (data.py). Cada panel se refresca
solo y, si la base no responde, lo dice en lugar de romperse.
"""

from datetime import UTC, datetime
from decimal import Decimal

import altair as alt
import pandas as pd
import streamlit as st

from data import DatabaseUnavailable, query

# Paleta (skill dataviz, tema claro). Estado: fija y reservada, siempre con su etiqueta.
STATUS = {"good": "#0aac23", "warning": "#fbb315", "serious": "#f18a59", "critical": "#dc3c3d"}
NEUTRAL = "#c2c2c2"
# Categórica en orden fijo: el color sigue al proveedor, nunca a su posición en la ventana.
PROVIDERS = {"gemini": "#257de0", "ollama": "#f47230", "mock": "#00b894"}
SERIES = ["#257de0", "#f47230"]  # p50, p95
INK_SECONDARY = "#666666"

NODE_STATE = {  # estado de nodos.sql → (color, ícono)
    "vivo": (STATUS["good"], "🟢"),
    "sin respuesta": (STATUS["warning"], "🟠"),
    "caído": (STATUS["critical"], "🔴"),
}
OUTCOMES = {  # columna de errores.sql → (etiqueta, color)
    "http_200": ("200 éxito", STATUS["good"]),
    "http_429": ("429 sin presupuesto", STATUS["warning"]),
    "http_502": ("502 proveedores caídos", STATUS["critical"]),
    "no_cerradas": ("sin cerrar", STATUS["serious"]),
    "en_curso": ("en curso", NEUTRAL),
}
NO_CERRADA_S = 120  # errores.sql: más de lo que puede tardar una petición


def money(value) -> str:
    """NUMERIC exacto, sin ceros de más: el valor que guarda la base, no un float redondeado."""
    text = format(Decimal(value), "f")
    return "US$ " + (text.rstrip("0").rstrip(".") if "." in text else text)


def unavailable(panel: str, exc: DatabaseUnavailable) -> None:
    st.warning(
        f"**{panel}: la base no responde.** Se reintenta en el próximo refresco. ({exc})", icon="⚠️"
    )


def window_axis() -> alt.X:
    """Eje continuo de tiempo, para las líneas."""
    return alt.X(
        "ventana:T",
        title=None,
        scale=alt.Scale(type="utc"),  # como las barras y la barra lateral: horas en UTC
        axis=alt.Axis(format="%H:%M:%S", labelColor=INK_SECONDARY),
    )


def window_labels(desde: pd.Timestamp, paso_s: int) -> list[str]:
    """Todas las ventanas desde la primera con datos hasta ahora, incluidas las vacías: un nodo
    caído deja ventanas sin peticiones, y el hueco es justo lo que hay que ver."""
    ahora = pd.Timestamp.now(tz="UTC").floor(f"{paso_s}s")
    return [v.strftime("%H:%M:%S") for v in pd.date_range(desde, ahora, freq=f"{paso_s}s")]


def window_bands(dominio: list[str]) -> alt.X:
    """Una banda por ventana, para las barras: con un eje continuo quedarían de un píxel."""
    return alt.X(
        "etiqueta:O",
        title=None,
        sort=dominio,
        axis=alt.Axis(labelAngle=0, labelColor=INK_SECONDARY, labelOverlap="greedy"),
        scale=alt.Scale(domain=dominio, paddingInner=0.2),
    )


# --- Página y controles ---------------------------------------------------------------------------

st.set_page_config(page_title="LLM Gateway · Dashboard", page_icon="📊", layout="wide")
st.title("LLM Gateway distribuido")

with st.sidebar:
    st.header("Ventana")
    minutos = st.slider("Últimos minutos", 1, 60, 10)
    paso_s = st.select_slider("Agrupar cada (s)", [5, 10, 15, 30, 60], value=5)
    refresco = st.select_slider("Refrescar cada (s)", [2, 3, 5, 10, 30], value=3)
    try:
        equipos = query("gasto", {"period": datetime.now(UTC).date().replace(day=1)})
        opciones = {"Todos": None} | dict(zip(equipos["equipo"], equipos["team_id"], strict=True))
    except DatabaseUnavailable:
        opciones = {"Todos": None}
    equipo = st.selectbox("Equipo", list(opciones))
    team_id = opciones[equipo]
    st.caption("Horas en UTC. Fuente: db/queries/dashboard/.")

serie = {"minutos": minutos, "paso_s": paso_s, "team_id": team_id}


# --- Nodos ----------------------------------------------------------------------------------------


@st.fragment(run_every=refresco)
def nodos_panel() -> None:
    st.subheader("Clúster YugabyteDB")
    try:
        nodos = query("nodos")
    except DatabaseUnavailable as exc:
        unavailable("Nodos", exc)
        return
    columnas = st.columns(max(len(nodos), 1))
    for col, fila in zip(columnas, nodos.itertuples(), strict=False):
        color, icono = NODE_STATE.get(fila.estado, (NEUTRAL, "⚪"))
        with col, st.container(border=True):
            st.markdown(
                f"**{fila.nodo}** &nbsp; {icono} "
                f"<span style='color:{color};font-weight:600'>{fila.estado}</span>",
                unsafe_allow_html=True,
            )
            a, b, c = st.columns(3)
            a.metric("Líderes", int(fila.lideres))
            b.metric("Réplicas", int(fila.replicas))
            c.metric("Conexiones", "—" if pd.isna(fila.conexiones) else int(fila.conexiones))
            # pandas 3 representa el texto nulo como NaN, que es verdadero: se pide un str.
            if isinstance(fila.error, str) and fila.error:
                st.caption(f"Error: {fila.error[:120]}")
    with st.expander("Líderes de cada tablet"):
        try:
            tablets = query("tablets")
        except DatabaseUnavailable as exc:
            unavailable("Tablets", exc)
            return
        resumen = tablets.assign(lider=tablets["lider"].fillna("(eligiendo)")).pivot_table(
            index="tabla", columns="lider", values="tablet_id", aggfunc="count", fill_value=0
        )
        st.dataframe(resumen, width="stretch")


# --- Tráfico --------------------------------------------------------------------------------------


@st.fragment(run_every=refresco)
def trafico_panel() -> None:
    st.subheader("Peticiones")
    try:
        errores = query("errores", serie | {"no_cerrada_s": NO_CERRADA_S})
        peticiones = query("peticiones", serie)
    except DatabaseUnavailable as exc:
        unavailable("Tráfico", exc)
        return
    if errores.empty:
        st.info("Sin peticiones registradas en la ventana.")
        return
    dominio = window_labels(errores["ventana"].min(), paso_s)
    for df in (errores, peticiones):
        df["etiqueta"] = df["ventana"].dt.strftime("%H:%M:%S")

    ultimo = errores.iloc[-1]
    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Peticiones (última ventana)", int(ultimo["peticiones"]))
    m2.metric("Éxitos en la ventana", int(errores["http_200"].sum()))
    m3.metric("429 sin presupuesto", int(errores["http_429"].sum()))
    m4.metric("502 + sin cerrar", int(errores["http_502"].sum() + errores["no_cerradas"].sum()))

    largo = errores.melt(
        id_vars=["ventana", "etiqueta"],
        value_vars=list(OUTCOMES),
        var_name="clave",
        value_name="cantidad",
    )
    largo["respuesta"] = largo["clave"].map(lambda k: OUTCOMES[k][0])
    largo = largo[largo["cantidad"] > 0]
    orden = [etiqueta for etiqueta, _ in OUTCOMES.values()]
    resultado = (
        alt.Chart(largo, title="Resultado de cada petición")
        .mark_bar(cornerRadiusTopLeft=2, cornerRadiusTopRight=2, stroke="white", strokeWidth=1)
        .encode(
            x=window_bands(dominio),
            y=alt.Y("sum(cantidad):Q", title="peticiones", stack="zero"),
            color=alt.Color(
                "respuesta:N",
                scale=alt.Scale(domain=orden, range=[c for _, c in OUTCOMES.values()]),
                legend=alt.Legend(orient="top", title=None, columns=3),
            ),
            order=alt.Order("orden:Q"),
            tooltip=[
                alt.Tooltip("etiqueta:N", title="ventana (UTC)"),
                "respuesta:N",
                alt.Tooltip("sum(cantidad):Q", title="peticiones"),
            ],
        )
        .transform_calculate(orden=f"indexof({orden}, datum.respuesta)")
    )

    exitosas = peticiones[peticiones["http"] == 200]
    proveedores = list(PROVIDERS)
    por_proveedor = (
        alt.Chart(exitosas, title="Éxitos por proveedor")
        .mark_bar(cornerRadiusTopLeft=2, cornerRadiusTopRight=2, stroke="white", strokeWidth=1)
        .encode(
            x=window_bands(dominio),
            y=alt.Y("sum(peticiones):Q", title="peticiones", stack="zero"),
            color=alt.Color(
                "proveedor:N",
                scale=alt.Scale(domain=proveedores, range=list(PROVIDERS.values())),
                legend=alt.Legend(orient="top", title=None, columns=3),
            ),
            tooltip=[
                alt.Tooltip("etiqueta:N", title="ventana (UTC)"),
                "proveedor:N",
                alt.Tooltip("sum(peticiones):Q", title="peticiones"),
            ],
        )
    )
    izq, der = st.columns(2)
    izq.altair_chart(resultado, width="stretch")
    der.altair_chart(por_proveedor, width="stretch")
    with st.expander("Tabla de peticiones por ventana"):
        st.dataframe(errores, width="stretch", hide_index=True)


# --- Latencia -------------------------------------------------------------------------------------


@st.fragment(run_every=refresco)
def latencia_panel() -> None:
    st.subheader("Latencia de las peticiones exitosas")
    try:
        latencia = query("latencia", serie)
    except DatabaseUnavailable as exc:
        unavailable("Latencia", exc)
        return
    total = latencia[latencia["proveedor"].isna()]
    if total.empty:
        st.info("Sin peticiones exitosas en la ventana.")
        return
    total = total.assign(etiqueta=total["ventana"].dt.strftime("%H:%M:%S"))
    largo = total.melt(
        id_vars=["ventana", "etiqueta"],
        value_vars=["p50_ms", "p95_ms"],
        var_name="percentil",
        value_name="ms",
    )
    largo["percentil"] = largo["percentil"].map({"p50_ms": "p50", "p95_ms": "p95"})
    grafico = (
        alt.Chart(largo)
        .mark_line(strokeWidth=2, point=alt.OverlayMarkDef(size=36))
        .encode(
            x=window_axis(),
            y=alt.Y("ms:Q", title="milisegundos"),
            color=alt.Color(
                "percentil:N",
                scale=alt.Scale(domain=["p50", "p95"], range=SERIES),
                legend=alt.Legend(orient="top", title=None),
            ),
            tooltip=[alt.Tooltip("etiqueta:N", title="ventana (UTC)"), "percentil:N", "ms:Q"],
        )
    )
    st.altair_chart(grafico, width="stretch")
    with st.expander("Tabla de latencia por ventana y proveedor"):
        st.dataframe(latencia, width="stretch", hide_index=True)


# --- Gasto ----------------------------------------------------------------------------------------


@st.fragment(run_every=refresco)
def gasto_panel() -> None:
    periodo = datetime.now(UTC).date().replace(day=1)
    st.subheader(f"Gasto por equipo · {periodo:%Y-%m}")
    try:
        gasto = query("gasto", {"period": periodo})
    except DatabaseUnavailable as exc:
        unavailable("Gasto", exc)
        return
    vista = pd.DataFrame(
        {
            "Equipo": gasto["equipo"],
            "Presupuesto": gasto["presupuesto"].map(money),
            "Gastado": gasto["gastado"].map(money),
            "Disponible": gasto["disponible"].map(money),
            "Usado": gasto["pct_usado"].astype(float),
        }
    )
    st.dataframe(
        vista,
        width="stretch",
        hide_index=True,
        column_config={
            "Usado": st.column_config.ProgressColumn(
                "Usado", format="%.2f %%", min_value=0, max_value=100
            )
        },
    )
    st.caption(
        "Gastado = costo real de las exitosas + reservas abiertas (team_usage.spent), exacto."
    )


nodos_panel()
trafico_panel()
latencia_panel()
gasto_panel()
