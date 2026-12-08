"""Prueba de carga del gateway (informe §9, issue #20), contra el proveedor simulado.

Cada usuario pide sin pausa `POST /v1/chat/completions` con el alias `mock`, por Nginx. Son
resultados esperados el 200 y el 429 (el presupuesto frenó); un 5xx o un error de red es un fallo.

Además de las estadísticas de Locust, escribe una fila por petición en RESPUESTAS_CSV, que usan
escenario.py (latencia por fase) y scripts/verificar_integridad.py (cruce con la base).
Variables: API_KEY (obligatoria), RESPUESTAS_CSV (por defecto results/respuestas.csv).
"""

import csv
import os
import time
from pathlib import Path

from locust import HttpUser, constant, events, task

COLUMNAS = ["request_id", "status", "inicio", "latencia_ms", "instancia"]
ESPERADOS = {200, 429}
_archivo = None
_escritor = None


@events.test_start.add_listener
def abrir_csv(**_):
    global _archivo, _escritor
    ruta = Path(os.environ.get("RESPUESTAS_CSV", "results/respuestas.csv"))
    ruta.parent.mkdir(parents=True, exist_ok=True)
    _archivo = ruta.open("w", newline="", encoding="utf-8")
    _escritor = csv.writer(_archivo)
    _escritor.writerow(COLUMNAS)


@events.test_stop.add_listener
def cerrar_csv(**_):
    if _archivo:
        _archivo.close()


def registrar(request_id: str, status: int, inicio: float, instancia: str) -> None:
    latencia_ms = round((time.time() - inicio) * 1000)
    _escritor.writerow([request_id, status, f"{inicio:.3f}", latencia_ms, instancia])


class Equipo(HttpUser):
    """Una aplicación del equipo: pide una respuesta tras otra, sin pausa."""

    wait_time = constant(0)

    def on_start(self):
        self.client.headers["Authorization"] = f"Bearer {os.environ['API_KEY']}"

    @task
    def chat(self):
        inicio = time.time()
        with self.client.post(
            "/v1/chat/completions",
            json={"model": "mock", "messages": [{"role": "user", "content": "Hola"}]},
            name="chat mock",
            catch_response=True,
            timeout=240,  # como proxy_read_timeout de Nginx: el peor caso de una petición
        ) as respuesta:
            status = respuesta.status_code or 0  # 0: sin respuesta (error de red)
            registrar(
                respuesta.headers.get("X-Request-Id", ""),
                status,
                inicio,
                respuesta.headers.get("X-Gateway-Instance", ""),
            )
            if status in ESPERADOS:
                respuesta.success()
            else:
                respuesta.failure(f"HTTP {status}")
