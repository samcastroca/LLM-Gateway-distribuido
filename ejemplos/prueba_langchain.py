# /// script
# requires-python = ">=3.11"
# dependencies = ["langchain-openai>=1.0"]
# ///
"""Prueba del gateway con LangChain (#64): presupuesto y fallos de nodos, en vivo.

Manda peticiones con ChatOpenAI, varias a la vez, e imprime cada segundo cuántas respondieron 200,
cuántas 429 (presupuesto agotado) y cuántas 503 (la base sin quórum), con su latencia. Pensado para
dejarlo corriendo mientras se mira el dashboard y se apagan nodos (ver ejemplos/README.md).

    export API_KEY=$(uv run --directory scripts generar_api_key.py crear herramientas-internas)
    uv run ejemplos/prueba_langchain.py                      # mock, 8 a la vez, hasta Ctrl+C
    uv run ejemplos/prueba_langchain.py --modelo gemini --concurrencia 2 --segundos 60
    uv run ejemplos/prueba_langchain.py --agente --modelo chat-default   # una pregunta con herramienta
"""

import argparse
import os
import statistics
import sys
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

import openai
from langchain_core.messages import HumanMessage, ToolMessage
from langchain_core.tools import tool
from langchain_openai import ChatOpenAI

# En Windows, «localhost» intenta primero IPv6 y suma hasta 2 s por petición.
GATEWAY = "http://127.0.0.1:8080/v1"
NOMBRES = {200: "200 ok", 429: "429 sin presupuesto", 503: "503 base sin quórum"}


def modelo(args) -> ChatOpenAI:
    return ChatOpenAI(
        model=args.modelo,
        base_url=GATEWAY,
        api_key=args.key,
        max_tokens=args.max_tokens,
        max_retries=0,  # sin reintentos del cliente: se ve exactamente lo que responde el gateway
        timeout=240,  # el gateway reintenta hasta 60 s antes de responder 503
    )


def carga(args) -> None:
    llm = modelo(args)
    lock = threading.Lock()
    segundo: Counter = Counter()
    latencias: list[float] = []
    total: Counter = Counter()
    fin = time.monotonic() + args.segundos if args.segundos else float("inf")
    parar = threading.Event()

    def una_peticion() -> None:
        inicio = time.monotonic()
        try:
            llm.invoke("Hola, ¿qué es un clúster distribuido?")
            codigo = 200
        except openai.APIStatusError as exc:
            codigo = exc.status_code
        except openai.APIConnectionError:
            codigo = "sin conexión"
        with lock:
            segundo[codigo] += 1
            total[codigo] += 1
            if codigo == 200:
                latencias.append(time.monotonic() - inicio)

    def usuario() -> None:
        while not parar.is_set() and time.monotonic() < fin:
            una_peticion()

    print(f"{args.concurrencia} a la vez contra «{args.modelo}» en {GATEWAY}. Ctrl+C para parar.\n")
    arranque = time.monotonic()
    solo_429 = 0  # segundos seguidos en que solo llegaron 429
    with ThreadPoolExecutor(args.concurrencia) as pool:
        for _ in range(args.concurrencia):
            pool.submit(usuario)
        try:
            while time.monotonic() < fin and not parar.is_set():
                time.sleep(1)
                with lock:
                    solo_429 = solo_429 + 1 if set(segundo) == {429} else 0
                    resumen = ", ".join(
                        f"{NOMBRES.get(c, c)}: {n}" for c, n in sorted(segundo.items(), key=str)
                    )
                    lat = (
                        f"  latencia p50 {statistics.median(latencias):.2f} s" if latencias else ""
                    )
                    segundo.clear()
                    latencias.clear()
                print(
                    f"t={time.monotonic() - arranque:5.0f} s  {resumen or 'esperando respuestas…'}{lat}"
                )
                if solo_429 >= 3:
                    print("\n3 s seguidos solo con 429: el presupuesto del equipo está agotado.")
                    break
        except KeyboardInterrupt:
            print("\nParando: se esperan las peticiones en curso…")
        finally:
            parar.set()

    print("\nTotal:", ", ".join(f"{NOMBRES.get(c, c)}: {n}" for c, n in total.items()))


@tool
def clima(ciudad: str) -> str:
    """Devuelve el clima actual de una ciudad."""
    return f"En {ciudad}: 14 °C y nublado."


def agente(args) -> None:
    """El ciclo de un agente: el modelo pide la herramienta, se ejecuta y vuelve a responder."""
    llm = modelo(args).bind_tools([clima])
    mensajes = [HumanMessage("¿Qué clima hace en Bogotá? Usa la herramienta.")]
    for _ in range(4):
        respuesta = llm.invoke(mensajes)
        mensajes.append(respuesta)
        if not respuesta.tool_calls:
            break
        for llamada in respuesta.tool_calls:
            print(f"el modelo llama a {llamada['name']}({llamada['args']})")
            mensajes.append(ToolMessage(clima.invoke(llamada["args"]), tool_call_id=llamada["id"]))
    print("respuesta final:", respuesta.content)
    print("tokens:", respuesta.usage_metadata)


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument(
        "--key", default=os.environ.get("API_KEY"), help="API key (o la variable API_KEY)"
    )
    p.add_argument("--modelo", default="mock", help="mock, ollama, gemini o chat-default")
    p.add_argument("--concurrencia", type=int, default=8, help="peticiones a la vez")
    p.add_argument("--segundos", type=int, default=0, help="duración; 0 = hasta Ctrl+C")
    p.add_argument(
        "--max-tokens", type=int, default=512, help="límite de salida (cuenta en la reserva)"
    )
    p.add_argument(
        "--agente", action="store_true", help="una pregunta con herramienta, en vez de carga"
    )
    args = p.parse_args()
    if not args.key:
        sys.exit("Falta la API key: --key sk-gw-... o la variable API_KEY.")
    if args.agente:
        agente(args)
    else:
        carga(args)


if __name__ == "__main__":
    main()
