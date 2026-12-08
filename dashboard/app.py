"""Dashboard del LLM Gateway: monitoreo (#17) y administración de API keys (#58).

Este archivo solo enruta; cada página está en app_pages/.
"""

import streamlit as st

st.set_page_config(page_title="LLM Gateway · Dashboard", page_icon="📊", layout="wide")
st.navigation(
    [
        st.Page("app_pages/monitoreo.py", title="Monitoreo", icon=":material/monitoring:"),
        st.Page("app_pages/claves.py", title="API keys", icon=":material/key:"),
    ]
).run()
