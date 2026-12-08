"""Análisis de respuestas.csv: latencia por fase y tiempo de recuperación (issue #20).

Las fases se cuentan por el inicio de cada petición, relativo al comienzo de la prueba:
  antes     desde el comienzo hasta el apagado del nodo
  durante   desde el apagado hasta que el tráfico se recupera
  después   desde la recuperación hasta el final

Recuperado: el primer segundo, desde el apagado, a partir del cual hay peticiones exitosas en cada
uno de los VENTANA_S segundos siguientes y su p95 vuelve a la línea base (umbral abajo). Así, un
segundo vacío durante la pausa nunca cuenta como recuperado.
"""

import csv
import math
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

VENTANA_S = 5


@dataclass(frozen=True)
class Respuesta:
    request_id: str
    status: int
    inicio: float  # epoch, s
    latencia_ms: int
    instancia: str

    @property
    def fin(self) -> float:
        return self.inicio + self.latencia_ms / 1000


def leer(ruta: Path) -> list[Respuesta]:
    with ruta.open(newline="", encoding="utf-8") as f:
        return [
            Respuesta(
                f["request_id"],
                int(f["status"]),
                float(f["inicio"]),
                int(f["latencia_ms"]),
                f["instancia"],
            )  # fmt: skip
            for f in csv.DictReader(f)
        ]


def percentil(valores: list[float], p: float) -> float | None:
    """Percentil continuo (interpolación lineal), como percentile_cont de PostgreSQL."""
    if not valores:
        return None
    orden = sorted(valores)
    pos = (len(orden) - 1) * p
    bajo, alto = math.floor(pos), math.ceil(pos)
    return orden[bajo] + (orden[alto] - orden[bajo]) * (pos - bajo)


def resumen(latencias: list[int]) -> dict:
    return {
        "peticiones": len(latencias),
        "p50_ms": _redondo(percentil(latencias, 0.50)),
        "p95_ms": _redondo(percentil(latencias, 0.95)),
        "max_ms": max(latencias) if latencias else None,
    }


def umbral_ms(base_p95: float) -> float:
    """Latencia de «vuelta a la normalidad»: 1.5 veces el p95 base, y al menos 100 ms más."""
    return max(1.5 * base_p95, base_p95 + 100)


def recuperacion(
    exitosas: list[Respuesta], t0: float, apagado_s: float, base_p95: float
) -> float | None:
    """Segundos desde el apagado hasta que el tráfico vuelve a la línea base; None si no vuelve."""
    por_segundo: dict[int, list[int]] = {}
    for r in exitosas:
        por_segundo.setdefault(int(r.inicio - t0), []).append(r.latencia_ms)
    umbral = umbral_ms(base_p95)
    ultimo = max(por_segundo, default=0)

    def normal(s: int) -> bool:
        lat = por_segundo.get(s)
        return bool(lat) and percentil(lat, 0.95) <= umbral

    for s in range(math.ceil(apagado_s), ultimo - VENTANA_S + 2):
        if all(normal(s + i) for i in range(VENTANA_S)):
            return s - apagado_s
    return None


def pausa_max_s(exitosas: list[Respuesta], desde: float) -> float:
    """El tramo más largo sin ninguna respuesta exitosa, desde `desde` (epoch)."""
    fines = sorted(r.fin for r in exitosas if r.fin >= desde)
    if not fines:
        return 0.0
    return max(b - a for a, b in zip([desde, *fines], fines, strict=False))


def analizar(
    respuestas: list[Respuesta],
    t0: float,
    apagado_s: float | None,
    encendido_s: float | None,
    fin_s: float,
) -> dict:
    """Todo lo que reporta el escenario. Sin apagado (apagado_s None): solo la línea base."""
    exitosas = [r for r in respuestas if r.status == 200]
    rel = lambda r: r.inicio - t0  # noqa: E731
    resultado = {
        "por_codigo": dict(sorted(Counter(r.status for r in respuestas).items())),
        "por_instancia": dict(
            sorted(Counter(r.instancia or "(sin respuesta)" for r in respuestas).items())
        ),
        "fallos": sum(1 for r in respuestas if r.status not in (200, 429)),
        "primer_429_s": _redondo(
            min((rel(r) for r in respuestas if r.status == 429), default=None), 1
        ),
    }
    if apagado_s is None:
        resultado["fases"] = {"antes": resumen([r.latencia_ms for r in exitosas])}
        return resultado

    antes = [r.latencia_ms for r in exitosas if rel(r) < apagado_s]
    base = resumen(antes)
    rec = recuperacion(exitosas, t0, apagado_s, base["p95_ms"] or 0)
    recuperado_s = apagado_s + rec if rec is not None else fin_s
    resultado["fases"] = {
        "antes": base,
        "durante": resumen([r.latencia_ms for r in exitosas if apagado_s <= rel(r) < recuperado_s]),
        "despues": resumen([r.latencia_ms for r in exitosas if rel(r) >= recuperado_s]),
    }
    resultado["recuperacion_s"] = _redondo(rec, 1)
    resultado["umbral_ms"] = _redondo(umbral_ms(base["p95_ms"] or 0))
    resultado["pausa_max_s"] = round(pausa_max_s(exitosas, t0 + apagado_s), 1)
    hasta = encendido_s if encendido_s is not None else fin_s
    resultado["exitosas_con_el_nodo_apagado"] = sum(
        1 for r in exitosas if apagado_s <= rel(r) < hasta
    )
    return resultado


def _redondo(valor: float | None, decimales: int = 0):
    if valor is None:
        return None
    return round(valor, decimales) if decimales else round(valor)
