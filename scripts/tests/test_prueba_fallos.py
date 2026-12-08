"""Tests de las partes de prueba_fallos.py (issue #18) que no apagan nodos.

El ciclo completo apaga contenedores, así que no corre en pytest: se corre a mano
(`uv run --directory scripts prueba_fallos.py`) y su salida va en el PR y en docs/pruebas.md.
"""

import argparse
from itertools import chain, repeat

import pytest

import prueba_fallos
from prueba_fallos import Prueba, parsear_haproxy, pausa_de_escrituras

CSV_HAPROXY = """# pxname,svname,qcur,status,weight
ysql,FRONTEND,,OPEN,
yb_nodes,yb-node-1,0,UP,1
yb_nodes,yb-node-2,0,DOWN,1
yb_nodes,yb-node-3,0,UP 1/2,1
yb_nodes,BACKEND,0,UP,2
stats,FRONTEND,,OPEN,
"""


def test_parsear_haproxy_solo_los_servidores_del_backend():
    assert parsear_haproxy(CSV_HAPROXY) == {
        "yb-node-1": "UP",
        "yb-node-2": "DOWN",
        "yb-node-3": "UP 1/2",  # bajando: un chequeo fallido
    }


def test_pausa_de_escrituras_la_mas_larga_que_empieza_en_la_falla():
    completadas = [1.0, 2.0, 3.0, 10.1, 10.2, 31.0, 31.1, 31.2]
    # Falla en t=10: la pausa larga va de 10.2 a 31.0.
    assert pausa_de_escrituras(completadas, desde=10.0, hasta=50.0) == (10.2, 31.0)


def test_pausa_cuenta_desde_la_ultima_escritura_antes_de_la_falla():
    # Ninguna escritura entre la falla (t=4) y t=20: la pausa empieza en la última previa.
    assert pausa_de_escrituras([1.0, 3.5, 20.0, 20.5], desde=4.0, hasta=30.0) == (3.5, 20.0)


def test_pausa_sin_escrituras_despues_de_la_falla():
    assert pausa_de_escrituras([1.0, 2.0], desde=4.0, hasta=30.0) is None


def estado_sano(**cambios):
    nodos = prueba_fallos.NODOS
    estado = {
        "haproxy": dict.fromkeys(nodos, "UP"),
        "master": {"dead_nodes": [], "under_replicated_tablets": []},
        "tservers": dict.fromkeys(nodos, ("ALIVE", 52)),
        "servidores": sorted(nodos),
        "ysql": dict.fromkeys(nodos, True),
        "lideres": dict.fromkeys(nodos, 17),
    }
    for clave, valor in cambios.items():
        estado[clave] = {**estado[clave], **valor} if isinstance(valor, dict) else valor
    return estado


def test_sano():
    assert Prueba.sano(estado_sano())


@pytest.mark.parametrize(
    ("cambio", "por_que"),
    [
        ({"haproxy": {"yb-node-2": "DOWN"}}, "HAProxy no lo tiene UP"),
        ({"servidores": ["yb-node-1", "yb-node-3"]}, "el master no lo lista"),
        ({"master": {"under_replicated_tablets": ["840fe80e"]}}, "tablets sub-replicadas"),
        ({"master": {"dead_nodes": ["5fa68488"]}}, "nodo muerto para el master"),
        ({"tservers": {"yb-node-2": ("ALIVE", 50)}}, "le faltan réplicas a un nodo"),
        ({"tservers": {"yb-node-2": ("DEAD", 52)}}, "el master lo da por muerto"),
        ({"ysql": {"yb-node-3": False}}, "todavía no acepta conexiones YSQL"),
        ({"master": None}, "sin respuesta del master"),
        ({"haproxy": None}, "sin respuesta de HAProxy"),
    ],
)
def test_no_sano(cambio, por_que):
    assert not Prueba.sano(estado_sano(**cambio)), por_que


def test_sincronizado_exige_lideres_en_el_nodo_que_volvio():
    estado = estado_sano(lideres={"yb-node-2": 0})
    assert Prueba.sano(estado)
    assert not Prueba.sano(estado, con_lideres=("yb-node-2",))


def test_esperar_exige_lecturas_seguidas():
    prueba = Prueba(argparse.Namespace())
    lecturas = iter([True, False, True, True, True])
    assert prueba.esperar(lambda: next(lecturas), limite=5, cada=0, veces=3) is not None
    lecturas = chain([True, False, True, True, False], repeat(False))
    assert prueba.esperar(lambda: next(lecturas), limite=0.2, cada=0, veces=3) is None


def test_opciones_por_defecto():
    a = prueba_fallos.parsear([])
    assert (a.caso, a.nodo, a.segundo, a.equipo) == ("todo", "yb-node-2", "yb-node-3", "soporte")
    assert a.caido_s > 20  # más que la pausa de las escrituras (~15-18 s)
    assert a.limite_s == 300
