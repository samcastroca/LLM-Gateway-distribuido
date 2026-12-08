import csv

import pytest

from analisis import (
    Respuesta,
    analizar,
    leer,
    pausa_max_s,
    percentil,
    recuperacion,
    umbral_ms,
)
from locustfile import COLUMNAS

T0 = 1_000_000.0


def serie(desde_s: int, hasta_s: int, latencia_ms: int, status: int = 200, por_segundo: int = 4):
    """Peticiones que empiezan en cada segundo de [desde_s, hasta_s), todas con esa latencia."""
    return [
        Respuesta(
            f"id-{s}-{i}", status, T0 + s + i / por_segundo, latencia_ms, f"gateway-{i % 2 + 1}"
        )
        for s in range(desde_s, hasta_s)
        for i in range(por_segundo)
    ]


def test_percentil_continuo_como_postgres():
    assert percentil([1, 2, 3, 4], 0.5) == 2.5
    assert percentil([10], 0.95) == 10
    assert percentil([], 0.5) is None


def test_umbral_de_vuelta_a_la_normalidad():
    assert umbral_ms(300) == 450  # 1.5 × p95
    assert umbral_ms(100) == 200  # al menos p95 + 100 ms


def test_recuperacion_tras_una_pausa():
    # Normal hasta t=40, nada de t=40 a t=55 (pausa), lento de t=55 a t=58, normal desde t=58.
    datos = serie(0, 40, 200) + serie(55, 58, 15_000) + serie(58, 90, 210)
    assert recuperacion(datos, T0, apagado_s=40, base_p95=200) == 18  # t=58 - t=40


def test_un_segundo_vacio_nunca_cuenta_como_recuperado():
    # Solo 3 segundos normales seguidos (menos que la ventana de 5): no hay recuperación.
    datos = serie(0, 40, 200) + serie(50, 53, 200)
    assert recuperacion(datos, T0, apagado_s=40, base_p95=200) is None


def test_pausa_mas_larga_sin_respuestas():
    datos = serie(0, 40, 200, por_segundo=1) + serie(55, 60, 200, por_segundo=1)
    # Última antes de la pausa termina en t=39.2; la primera después, en t=55.2.
    assert pausa_max_s(datos, T0 + 40) == pytest.approx(15.2, abs=0.01)


def test_analizar_fases_conteos_y_presupuesto():
    datos = (
        serie(0, 40, 200)
        + serie(55, 58, 15_000)
        + serie(58, 80, 210)
        + serie(80, 90, 30, status=429)  # el presupuesto se agotó
        + [Respuesta("", 0, T0 + 45, 120_000, "")]  # una sin respuesta
    )
    r = analizar(datos, T0, apagado_s=40, encendido_s=70, fin_s=90)
    assert r["por_codigo"] == {0: 1, 200: 260, 429: 40}
    assert r["fallos"] == 1
    assert r["primer_429_s"] == 80
    assert r["recuperacion_s"] == 18
    assert r["fases"]["antes"] == {"peticiones": 160, "p50_ms": 200, "p95_ms": 200, "max_ms": 200}
    assert r["fases"]["durante"]["peticiones"] == 12  # t=55 a t=58
    assert r["fases"]["despues"]["p95_ms"] == 210
    assert r["exitosas_con_el_nodo_apagado"] == 12 + 4 * 12  # de t=40 a t=70
    assert set(r["por_instancia"]) == {"gateway-1", "gateway-2", "(sin respuesta)"}


def test_sin_fallo_solo_linea_base():
    r = analizar(serie(0, 30, 200), T0, apagado_s=None, encendido_s=None, fin_s=30)
    assert list(r["fases"]) == ["antes"]
    assert "recuperacion_s" not in r


def test_lee_el_csv_que_escribe_el_locustfile(tmp_path):
    ruta = tmp_path / "respuestas.csv"
    with ruta.open("w", newline="", encoding="utf-8") as f:
        escritor = csv.writer(f)
        escritor.writerow(COLUMNAS)
        escritor.writerow(
            ["3f2b8c1e-9a4d-4e7b-8c55-1d2e3f4a5b6c", 200, "1000000.500", 210, "gateway-2"]
        )
        escritor.writerow(["", 0, "1000001.000", 120000, ""])
    filas = leer(ruta)
    assert filas[0] == Respuesta(
        "3f2b8c1e-9a4d-4e7b-8c55-1d2e3f4a5b6c", 200, 1000000.5, 210, "gateway-2"
    )
    assert filas[1].status == 0
    # verificar_integridad.py necesita exactamente estas dos columnas (scripts/README.md).
    assert {"request_id", "status"} <= set(COLUMNAS)
