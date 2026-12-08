"""Escenario de demostración del informe §9 en un solo comando (issue #20).

1. Crea una API key del equipo (por defecto `herramientas-internas`, el de US$1).
2. Corre Locust sin interfaz contra Nginx, con el proveedor simulado.
3. A mitad de la prueba apaga un nodo de YugabyteDB y después lo enciende.
4. Mide la latencia antes, durante y después, el tiempo de recuperación y cuánto tarda el nodo en
   volver a estar sano.
5. Corre scripts/verificar_integridad.py con el CSV de respuestas.
6. Revoca la clave (siempre) y deja el resumen en <salida>/resumen.md y resumen.json.

Desde loadtest/, con el sistema completo levantado:
    uv run escenario.py                       # 120 s, 8 usuarios, yb-node-2 apagado de t=40 a t=80
    uv run escenario.py --sin-fallo           # solo la línea base

Sale con 0 si no hubo fallos (5xx o sin respuesta) y la integridad dio TODO OK; con 1 si no.
"""

import argparse
import json
import os
import subprocess
import sys
import threading
import time
from datetime import UTC, datetime
from pathlib import Path

from analisis import analizar, leer

AQUI = Path(__file__).resolve().parent
SCRIPTS = AQUI.parent / "scripts"


def uv_scripts(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["uv", "run", "--directory", str(SCRIPTS), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=os.environ | {"PYTHONUTF8": "1"},
    )


def docker(*args: str) -> str:
    return subprocess.run(
        ["docker", *args], capture_output=True, text=True, check=True
    ).stdout.strip()


def esperar_sano(nodo: str, limite_s: float = 300) -> float | None:
    """Segundos hasta que el healthcheck del contenedor vuelve a `healthy`."""
    inicio = time.monotonic()
    while time.monotonic() - inicio < limite_s:
        if docker("inspect", "-f", "{{.State.Health.Status}}", nodo) == "healthy":
            return round(time.monotonic() - inicio, 1)
        time.sleep(1)
    return None


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="escenario.py", description=__doc__.split("\n")[0])
    p.add_argument("--usuarios", type=int, default=8, help="usuarios concurrentes de Locust")
    p.add_argument("--duracion", type=int, default=120, help="segundos de carga")
    p.add_argument("--apagar-a", type=int, default=40, help="segundo en que se apaga el nodo")
    p.add_argument("--encender-a", type=int, default=80, help="segundo en que se enciende")
    p.add_argument("--sin-fallo", action="store_true", help="no apagar ningún nodo")
    p.add_argument("--nodo", default="yb-node-2")
    p.add_argument("--equipo", default="herramientas-internas")
    p.add_argument("--gateway", default="http://localhost:8080", help="Nginx")
    p.add_argument(
        "--salida", type=Path, help="carpeta de resultados (por defecto results/<fecha>)"
    )
    args = p.parse_args(argv)

    salida = args.salida or AQUI / "results" / datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    salida.mkdir(parents=True, exist_ok=True)
    respuestas_csv = (salida / "respuestas.csv").resolve()

    creada = uv_scripts("generar_api_key.py", "crear", args.equipo)
    if creada.returncode != 0:
        print(f"No se pudo crear la clave de {args.equipo}:\n{creada.stderr}", file=sys.stderr)
        return 2
    clave = creada.stdout.strip()
    eventos: dict[str, float] = {}
    try:
        locust = [
            sys.executable, "-m", "locust", "-f", str(AQUI / "locustfile.py"), "--headless",
            "-u", str(args.usuarios), "-r", str(args.usuarios), "-t", f"{args.duracion}s",
            "--stop-timeout", "120", "--host", args.gateway, "--csv", str(salida / "locust"),
            "--only-summary",
        ]  # fmt: skip
        env = os.environ | {"API_KEY": clave, "RESPUESTAS_CSV": str(respuestas_csv)}
        t0 = time.time()
        proceso = subprocess.Popen(locust, cwd=AQUI, env=env)

        def accion(nombre: str, *docker_args: str):
            docker(*docker_args)
            eventos[nombre] = round(time.time() - t0, 1)
            print(f"t={eventos[nombre]:6.1f}s  docker {' '.join(docker_args)}", flush=True)
            if nombre == "encendido":
                sano = esperar_sano(args.nodo)
                if sano is not None:
                    eventos["sano"] = round(eventos["encendido"] + sano, 1)

        timers = []
        if not args.sin_fallo:
            timers = [
                threading.Timer(args.apagar_a, accion, ("apagado", "stop", args.nodo)),
                threading.Timer(args.encender_a, accion, ("encendido", "start", args.nodo)),
            ]
            for t in timers:
                t.start()
        proceso.wait()
        for t in timers:
            t.join()
        fin_s = round(time.time() - t0, 1)
    finally:
        uv_scripts("generar_api_key.py", "revocar", clave)

    resultado = analizar(
        leer(respuestas_csv), t0, eventos.get("apagado"), eventos.get("encendido"), fin_s
    )
    resultado |= {
        "comando": " ".join(sys.argv[1:]) or "(por defecto)",
        "usuarios": args.usuarios,
        "duracion_s": args.duracion,
        "equipo": args.equipo,
        "nodo": None if args.sin_fallo else args.nodo,
        "eventos_s": eventos,
        "nodo_sano_tras_encender_s": (
            round(eventos["sano"] - eventos["encendido"], 1) if "sano" in eventos else None
        ),
    }

    # La ventana exacta de esta corrida: con el margen por defecto (60 s), una corrida anterior del
    # mismo equipo hecha poco antes sumaría sus éxitos a estos.
    def iso(epoch: float) -> str:
        return datetime.fromtimestamp(epoch, UTC).strftime("%Y-%m-%dT%H:%M:%S")

    integridad = uv_scripts(
        "verificar_integridad.py", "--respuestas", str(respuestas_csv), "--equipo", args.equipo,
        "--desde", iso(t0 - 1), "--hasta", iso(t0 + fin_s + 1),
    )  # fmt: skip
    resultado["integridad_ok"] = integridad.returncode == 0
    resultado["integridad"] = integridad.stdout.strip()

    (salida / "resumen.json").write_text(
        json.dumps(resultado, indent=2, ensure_ascii=False), "utf-8"
    )
    md = informe(resultado)
    (salida / "resumen.md").write_text(md, encoding="utf-8")
    print("\n" + md)
    print(f"Resultados en {salida}")
    return 0 if resultado["fallos"] == 0 and resultado["integridad_ok"] else 1


def informe(r: dict) -> str:
    """Resumen en Markdown, listo para docs/pruebas.md."""
    lineas = [
        f"**Escenario:** {r['usuarios']} usuarios, {r['duracion_s']} s, equipo `{r['equipo']}`"
        + (
            f", `{r['nodo']}` apagado en t={r['eventos_s'].get('apagado')} s y encendido en "
            f"t={r['eventos_s'].get('encendido')} s."
            if r["nodo"]
            else ", sin fallas."
        ),
        "",
        f"- Respuestas por código: {r['por_codigo']}",
        f"- Fallos (5xx o sin respuesta): **{r['fallos']}**",
        f"- Por instancia: {r['por_instancia']}",
    ]
    if r["primer_429_s"] is not None:
        lineas.append(f"- El presupuesto empezó a frenar (primer 429) en t={r['primer_429_s']} s")
    lineas += ["", "| Fase | Exitosas | p50 (ms) | p95 (ms) | máx (ms) |", "|---|---|---|---|---|"]
    for fase, s in r["fases"].items():
        celdas = [s["peticiones"], s["p50_ms"], s["p95_ms"], s["max_ms"]]
        texto = " | ".join("—" if c is None else str(c) for c in celdas)
        lineas.append(f"| {fase} | {texto} |")
    if r["nodo"]:
        lineas += [
            "",
            "Fases por el **inicio** de cada petición: las que estaban en vuelo al apagar el nodo "
            "cuentan en «antes» (de ahí su máximo); si todos los usuarios esperaban esas, "
            "«durante» queda vacío.",
            "",
            f"- Tiempo de recuperación (desde el apagado hasta 5 s seguidos con p95 ≤ "
            f"{r['umbral_ms']} ms): **{r['recuperacion_s']} s**",
            f"- Tramo más largo sin respuestas exitosas: {r['pausa_max_s']} s",
            f"- Exitosas con el nodo apagado: {r['exitosas_con_el_nodo_apagado']}",
            f"- El nodo volvió a estar sano (healthcheck) {r['nodo_sano_tras_encender_s']} s "
            "después del `docker start`",
        ]
    lineas += [
        "",
        f"**Integridad** (`verificar_integridad.py --respuestas`): "
        f"{'TODO OK' if r['integridad_ok'] else 'FALLÓ'}",
        "",
        "```",
        r["integridad"],
        "```",
    ]
    return "\n".join(lineas) + "\n"


if __name__ == "__main__":
    sys.exit(main())
