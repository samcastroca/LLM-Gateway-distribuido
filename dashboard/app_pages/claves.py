"""Página «API keys» del dashboard (#58): crear, listar y revocar claves, con contraseña."""

import pandas as pd
import streamlit as st

import claves
from data import DatabaseUnavailable

st.title("API keys")

if not claves.admin_password():
    st.info(
        "**Desactivada.** Para administrar las claves desde aquí, define "
        "`DASHBOARD_ADMIN_PASSWORD` "
        "en `.env` y recrea el dashboard: `docker compose up -d --wait dashboard`. Mientras tanto: "
        "`uv run --directory scripts generar_api_key.py`.",
        icon="🔒",
    )
    st.stop()

if not st.session_state.get("admin"):
    with st.form("acceso"):
        intento = st.text_input("Contraseña de administración", type="password")
        if st.form_submit_button("Entrar"):
            if claves.contraseña_valida(intento):
                st.session_state["admin"] = True
                st.rerun()
            st.error("Contraseña incorrecta.")
    st.stop()

st.button("Cerrar sesión", on_click=lambda: st.session_state.pop("admin", None))

try:
    equipos = claves.equipos()
except DatabaseUnavailable as exc:
    st.warning(f"**La base no responde.** Vuelve a intentarlo en unos segundos. ({exc})", icon="⚠️")
    st.stop()

crear_col, revocar_col = st.columns(2)

with crear_col:
    st.subheader("Crear una clave")
    with st.form("crear"):
        equipo = st.selectbox("Equipo", list(equipos["equipo"]))
        if st.form_submit_button("Crear clave", type="primary"):
            team_id = equipos.loc[equipos["equipo"] == equipo, "team_id"].iloc[0]
            try:
                clave = claves.crear(team_id)
            except DatabaseUnavailable as exc:
                st.error(f"No se creó la clave: la base no respondió. ({exc})")
            else:
                st.success(f"Clave de **{equipo}** creada.")
                st.code(clave, language=None)
                st.warning(
                    "Cópiala ahora: **se muestra solo esta vez**. En la base queda únicamente su "
                    "hash, así que no se puede recuperar.",
                    icon="🔑",
                )
                st.code(
                    "from openai import OpenAI\n"
                    f'c = OpenAI(base_url="http://127.0.0.1:8080/v1", api_key="{clave}")',
                    language="python",
                )

try:
    lista = claves.listar()
except DatabaseUnavailable as exc:
    st.warning(f"**La base no responde.** ({exc})", icon="⚠️")
    st.stop()

with revocar_col:
    st.subheader("Revocar una clave")
    activas = lista[lista["estado"] == "active"]
    if activas.empty:
        st.caption("No hay claves activas.")
    else:
        etiquetas = {
            f"{f.prefijo} · {f.equipo} · {f.creada:%Y-%m-%d %H:%M} UTC": f.key_hash
            for f in activas.itertuples()
        }
        with st.form("revocar"):
            elegida = st.selectbox("Clave", list(etiquetas))
            confirmar = st.checkbox("El gateway dejará de aceptarla de inmediato")
            if st.form_submit_button("Revocar"):
                if not confirmar:
                    st.error("Marca la casilla para confirmar.")
                else:
                    try:
                        revocada = claves.revocar(etiquetas[elegida])
                    except DatabaseUnavailable as exc:
                        st.error(f"No se revocó: la base no respondió. ({exc})")
                    else:
                        st.success(
                            f"{elegida.split(' · ')[0]} revocada."
                            if revocada
                            else "Ya estaba revocada."
                        )
                        lista = claves.listar()

st.subheader("Claves emitidas")
st.caption("Solo el prefijo: la clave completa no está guardada en ningún lado.")
st.dataframe(
    lista.drop(columns="key_hash").assign(
        estado=lambda d: d["estado"].map({"active": "🟢 activa", "revoked": "⚪ revocada"}),
        creada=lambda d: pd.to_datetime(d["creada"], utc=True).dt.strftime("%Y-%m-%d %H:%M"),
        revocada=lambda d: pd.to_datetime(d["revocada"], utc=True).dt.strftime("%Y-%m-%d %H:%M"),
    ),
    hide_index=True,
    width="stretch",
)
