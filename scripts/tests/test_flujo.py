"""Tests de db/queries/ y de flujo.py (issue #11).

Los unitarios comprueban que las sentencias sean las del contrato y cómo se clasifican los
errores. Los de integración (fixture `base`, con YSQL_PRUEBAS_PORT) prueban la semántica contra
YugabyteDB: límite exacto del presupuesto, idempotencia de cada paso, atomicidad del cierre y una
carrera de reservas con 50 conexiones.
"""

import re
from decimal import Decimal
from pathlib import Path

import psycopg
import pytest
from psycopg import errors
from psycopg.types.json import Jsonb

import flujo
import prueba_concurrencia
from flujo import SQL, Estadisticas, Peticion, Sesion

RAIZ = Path(__file__).resolve().parents[2]
CONTRATO = (RAIZ / "docs" / "modelo-datos.md").read_text(encoding="utf-8")
SECCIONES = {
    "authenticate": ("1. Autenticación", 0),
    "model_price": ("Precio del modelo", 0),
    "reserve": ("2. Reserva atómica", 0),
    "open_period": ("2b. Abrir el período", 0),
    "reject": ("2c. Rechazo por presupuesto (429)", 0),
    "settle": ("4a. Cierre (200): una transacción", 0),
    "settle_payload": ("4a. Cierre (200): una transacción", 1),
    "release": ("4b. Liberación (502): una sentencia", 0),
    "find_request": ("Consultar una petición", 0),
    "cache_lookup": ("Caché de respuestas", 0),
    "cache_store": ("Caché: guardar una respuesta", 0),
}


def sentencias(sql: str) -> list[str]:
    """Sentencias sin comentarios de línea, BEGIN ni COMMIT, con el espacio normalizado."""
    sin_comentarios = "\n".join(
        linea for linea in sql.splitlines() if not linea.lstrip().startswith("--")
    )
    partes = (" ".join(p.split()) for p in sin_comentarios.split(";"))
    return [p for p in partes if p and p.upper() not in ("BEGIN", "COMMIT")]


# --- Unitarios -------------------------------------------------------------------------------


@pytest.mark.parametrize("nombre", sorted(SECCIONES))
def test_cada_archivo_es_la_sentencia_del_contrato(nombre):
    titulo, indice = SECCIONES[nombre]
    bloque = re.search(
        r"^### " + re.escape(titulo) + r".*?\n```sql\n(.*?)```", CONTRATO, re.S | re.M
    ).group(1)
    assert sentencias(SQL[nombre]) == [sentencias(bloque)[indice]]


def test_no_hay_archivos_de_mas():
    assert set(SQL) == set(SECCIONES)


@pytest.mark.parametrize("nombre", sorted(SECCIONES))
def test_el_hint_va_en_la_primera_linea(nombre):
    # pg_hint_plan solo lee el hint si es el primer comentario de la consulta.
    lineas = SQL[nombre].splitlines()
    assert all("/*+" not in linea for linea in lineas[1:])


@pytest.mark.parametrize("nombre", sorted(SECCIONES))
def test_los_comentarios_no_tienen_porcentajes(nombre):
    # psycopg interpreta %(x)s también dentro de los comentarios.
    comentarios = [linea for linea in SQL[nombre].splitlines() if linea.startswith("--")]
    assert not any("%" in linea for linea in comentarios)


@pytest.mark.parametrize(
    ("error", "tipo"),
    [
        (errors.SerializationFailure("x"), "transitorio"),  # 40001
        (errors.DeadlockDetected("x"), "transitorio"),  # 40P01
        (errors.QueryCanceled("x"), "transitorio"),  # 57014, statement_timeout
        (errors.InternalError_("GetTransactionStatus RPC timed out"), "interno"),  # XX000
        (errors.AdminShutdown("x"), "conexion"),  # 57P01
        (psycopg.OperationalError("server closed the connection unexpectedly"), "conexion"),
        (errors.ConnectionTimeout("connection timeout expired"), "conexion"),
        (errors.UniqueViolation("x"), "otro"),  # 23505: se resuelve aparte
        (errors.NotNullViolation("x"), "otro"),
        (errors.UndefinedTable("x"), "otro"),  # 42P01: error de programación
    ],
)
def test_clasificar(error, tipo):
    assert flujo.clasificar(error) == tipo


def test_describir_quita_identificadores_y_numeros():
    e = errors.InternalError_(
        "GetTransactionStatus RPC (request call id 1065434) to 172.18.0.3:9100 timed out after "
        "5.000s, txn 3f2b8c1e-9a4d-4e7b-8c55-1d2e3f4a5b6c"
    )
    assert flujo.describir(e) == (
        "XX000: GetTransactionStatus RPC (request call id N) to N.N:N timed out after Ns, txn <id>"
    )


# --- Integración (con base) ------------------------------------------------------------------


@pytest.fixture
def equipo(base):
    """Un equipo nuevo con presupuesto de US$0.003 y sin período abierto."""

    def crear(presupuesto="0.003"):
        return base.execute(
            "INSERT INTO teams (name, monthly_budget) VALUES (gen_random_uuid()::text, %s) "
            "RETURNING team_id",
            (Decimal(presupuesto),),
        ).fetchone()[0]

    return crear


@pytest.fixture
def sesion(conectar_base):
    s = Sesion(conectar_base, Estadisticas())
    yield s
    s.descartar()


def spent(base, team_id) -> Decimal:
    return base.execute("SELECT spent FROM team_usage WHERE team_id = %s", (team_id,)).fetchone()[0]


def log(base, p: Peticion):
    return base.execute(
        "SELECT status, cost, estimated_cost FROM request_logs WHERE request_id = %s",
        (p.request_id,),
    ).fetchone()


def payloads(base, p: Peticion) -> int:
    return base.execute(
        "SELECT count(*) FROM request_payloads WHERE request_id = %s", (p.request_id,)
    ).fetchone()[0]


CIERRE = dict(
    provider="mock", model="mock-1", prompt_tokens=5, completion_tokens=50,
    cost=Decimal("0.000505"), attempts=1, latency_ms=210,
    messages=[{"role": "user", "content": "Hola"}], response="simulada",
)  # fmt: skip


def test_la_reserva_abre_el_periodo_y_llega_al_limite_exacto(base, equipo, sesion):
    team_id = equipo("0.003")
    peticiones = [Peticion(team_id, Decimal("0.001")) for _ in range(4)]
    resultados = [sesion.reservar(p) for p in peticiones]

    assert resultados == [True, True, True, False]  # la tercera deja spent = budget
    assert spent(base, team_id) == Decimal("0.003")
    assert [log(base, p)[0] for p in peticiones] == ["reserved"] * 3 + ["rejected_budget"]


def test_repetir_una_reserva_no_cobra_dos_veces(base, equipo, sesion):
    team_id = equipo()
    p = Peticion(team_id, Decimal("0.001"))
    assert sesion.reservar(p)

    # La misma sentencia otra vez (un reintento tras un error ambiguo): 23505 y nada cambia,
    # porque el UPDATE y el INSERT son una sola sentencia (ADR 0004).
    with pytest.raises(errors.UniqueViolation):
        base.execute(SQL["reserve"], p.params())
    assert spent(base, team_id) == Decimal("0.001")
    # flujo.py lo resuelve consultando la petición.
    assert sesion.reservar(p) is True
    assert spent(base, team_id) == Decimal("0.001")


def test_el_cierre_ajusta_spent_al_costo_real_y_guarda_el_payload(base, equipo, sesion):
    team_id = equipo()
    p = Peticion(team_id, Decimal("0.001"))
    sesion.reservar(p)

    assert sesion.cerrar(p, **CIERRE) is True
    assert spent(base, team_id) == Decimal("0.000505")
    assert log(base, p) == ("success", Decimal("0.000505"), Decimal("0.001"))
    assert payloads(base, p) == 1

    # Reintentar el cierre: la sentencia (1) devuelve 0 filas y nada cambia.
    assert sesion.cerrar(p, **CIERRE) is False
    assert spent(base, team_id) == Decimal("0.000505") and payloads(base, p) == 1


def test_el_cierre_es_atomico_si_falla_el_insert_del_payload(base, equipo, sesion):
    team_id = equipo()
    p = Peticion(team_id, Decimal("0.001"))
    sesion.reservar(p)

    # response = NULL viola NOT NULL en request_payloads: falla el segundo INSERT.
    with pytest.raises(errors.NotNullViolation):
        sesion.cerrar(p, **{**CIERRE, "response": None})

    assert log(base, p) == ("reserved", Decimal("0"), Decimal("0.001"))  # ni el log...
    assert spent(base, team_id) == Decimal("0.001")  # ...ni el ajuste
    assert payloads(base, p) == 0
    # El cierre correcto después funciona.
    assert sesion.cerrar(p, **CIERRE) is True
    assert spent(base, team_id) == Decimal("0.000505")


def test_el_cierre_es_atomico_si_la_instancia_muere_a_mitad(base, equipo, sesion, conectar_base):
    team_id = equipo()
    p = Peticion(team_id, Decimal("0.001"))
    sesion.reservar(p)
    params = p.params(**{**CIERRE, "messages": Jsonb(CIERRE["messages"])})

    instancia = conectar_base()
    instancia.autocommit = False
    assert instancia.execute(SQL["settle"], params).fetchone() is not None  # (1) aplicada...
    instancia.close()  # ...y la conexión se cierra antes del INSERT del payload y del COMMIT

    assert log(base, p)[0] == "reserved"
    assert spent(base, team_id) == Decimal("0.001")
    assert payloads(base, p) == 0


def test_la_liberacion_devuelve_la_reserva_una_sola_vez(base, equipo, sesion):
    team_id = equipo()
    p = Peticion(team_id, Decimal("0.001"))
    sesion.reservar(p)

    assert sesion.liberar(p, attempts=3, latency_ms=900, error="los 3 fallaron") is True
    assert spent(base, team_id) == Decimal("0")
    assert log(base, p)[0] == "provider_error"
    assert sesion.liberar(p, attempts=3, latency_ms=900, error="otra vez") is False
    assert sesion.cerrar(p, **CIERRE) is False  # cerrar una liberada no cobra
    assert spent(base, team_id) == Decimal("0")


def test_carrera_de_50_conexiones_sin_sobregasto(base, capsys):
    # 50 conexiones x 2 reservas de US$0.001 contra US$0.02: exactamente 20 aprobadas.
    codigo = prueba_concurrencia.main(
        ["--port", str(base.info.port), "--base", "prueba_carrera", "--conexiones", "50",
         "reservas", "--por-conexion", "2", "--presupuesto", "0.02", "--costo", "0.001"]
    )  # fmt: skip
    salida = capsys.readouterr().out
    assert codigo == 0, salida
    assert "aprobadas: 20 " in salida
    with psycopg.connect(
        host="127.0.0.1", port=base.info.port, dbname="yugabyte", user="yugabyte",
        password="yugabyte", autocommit=True,
    ) as admin:  # fmt: skip
        admin.execute("DROP DATABASE IF EXISTS prueba_carrera")
