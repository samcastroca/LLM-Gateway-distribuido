"""Flujo de una petición contra la base, tal como lo define docs/modelo-datos.md (issue #11).

Implementación de referencia, síncrona, de la reserva (pasos 2, 2b y 2c), el cierre (4a) y la
liberación (4b), con los reintentos e idempotencia del contrato. La usan la prueba de concurrencia
y los tests; el gateway (#12, #13) hace lo mismo con psycopg asíncrono. Las sentencias salen de
db/queries/ sin cambios.
"""

import random
import re
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from uuid import UUID, uuid4

import psycopg
from psycopg import errors
from psycopg.types.json import Jsonb

QUERIES = Path(__file__).resolve().parents[1] / "db" / "queries"
SQL = {p.stem: p.read_text(encoding="utf-8") for p in sorted(QUERIES.glob("*.sql"))}

# La sentencia no se aplicó y se puede repetir tal cual: conflicto o deadlock que YSQL no resolvió
# con sus reintentos internos (read committed), o una sentencia cancelada por statement_timeout.
SQLSTATE_TRANSITORIOS = {"40001", "40P01", "57014"}
# La conexión se perdió o no se pudo abrir: si iba una escritura, no se sabe si hubo COMMIT
# (error ambiguo). Clase 08 (connection_exception) y 57P01-57P03 (el servidor se apaga).
SQLSTATE_CONEXION = ("08", "57P0")
# Error interno de YugabyteDB. Medido al apagar un nodo: un RPC a ese nodo vence
# ("GetTransactionStatus RPC ... timed out after 5.000s"). El resultado es incierto, como en un
# error de conexión, pero la sesión sigue sirviendo. Reintentarlo es seguro solo porque todas
# las escrituras del flujo son idempotentes por request_id (ADR 0004).
SQLSTATE_INTERNO = "XX000"
UUID_RE = re.compile(r"[0-9a-f]{8}-?[0-9a-f]{4}-?[0-9a-f]{4}-?[0-9a-f]{4}-?[0-9a-f]{12}")
NUMERO_RE = re.compile(r"\d+(\.\d+)?")


def periodo_actual() -> date:
    """Primer día del mes en UTC: se calcula una vez por petición (contrato)."""
    return datetime.now(UTC).date().replace(day=1)


def clasificar(e: Exception) -> str:
    """'transitorio', 'conexion', 'interno' u 'otro' (no se reintenta: error de programación o
    de datos, como 42xxx, 22xxx o 23xxx)."""
    estado = getattr(e, "sqlstate", None)
    if estado in SQLSTATE_TRANSITORIOS:
        return "transitorio"
    if estado == SQLSTATE_INTERNO:
        return "interno"
    if estado and estado.startswith(SQLSTATE_CONEXION):
        return "conexion"
    # Sin SQLSTATE: el socket se cerró o no se pudo conectar (psycopg lanza OperationalError).
    if isinstance(e, psycopg.OperationalError) and estado is None:
        return "conexion"
    return "otro"


def describir(e: Exception) -> str:
    """Clave para contar errores: SQLSTATE (o la clase) y la primera línea del mensaje, sin los
    identificadores ni los números que cambian de un error a otro."""
    lineas = str(e).strip().splitlines()
    mensaje = NUMERO_RE.sub("N", UUID_RE.sub("<id>", lineas[0] if lineas else ""))
    return f"{getattr(e, 'sqlstate', None) or type(e).__name__}: {mensaje[:110]}"


@dataclass
class Peticion:
    """Lo que el gateway sabe de una petición; los nombres son los parámetros del contrato."""

    team_id: UUID
    estimated_cost: Decimal
    request_id: UUID = field(default_factory=uuid4)
    period: date = field(default_factory=periodo_actual)
    model_alias: str = "mock"

    def params(self, **extra) -> dict:
        return {
            "request_id": self.request_id,
            "team_id": self.team_id,
            "period": self.period,
            "model_alias": self.model_alias,
            "estimated_cost": self.estimated_cost,
            **extra,
        }


@dataclass
class Estadisticas:
    """Errores vistos y cómo se resolvieron, sumados entre todos los hilos."""

    errores: Counter = field(default_factory=Counter)
    reintentos: Counter = field(default_factory=Counter)
    ambiguos_resueltos: Counter = field(default_factory=Counter)
    abandonadas: Counter = field(default_factory=Counter)


class AgotoReintentos(Exception):
    """La base no respondió tras los reintentos: el gateway respondería 503 (fail closed)."""


class Sesion:
    """Una conexión que se rehace cuando se cae, como haría el pool del gateway."""

    def __init__(self, conectar: Callable[[], psycopg.Connection], stats: Estadisticas):
        self._conectar = conectar
        self._conn: psycopg.Connection | None = None
        self.stats = stats
        # Se reintenta hasta este plazo total, en segundos; después, 503 (fail closed). Al apagar
        # un nodo, las escrituras se detienen unos 15 s (medido en #11): con menos plazo, el
        # gateway respondería 503 durante la conmutación.
        self.plazo = 30.0
        self.espera_inicial = 0.05
        self.espera_maxima = 1.0

    @property
    def conn(self) -> psycopg.Connection:
        if self._conn is None or self._conn.closed:
            self._conn = self._conectar()
        return self._conn

    def descartar(self) -> None:
        if self._conn is not None:
            try:
                self._conn.close()
            except Exception:
                pass
        self._conn = None

    def con_reintentos(
        self,
        paso: str,
        operacion: Callable[[], object],
        resolver: Callable[[], object] | None = None,
    ):
        """Ejecuta `operacion` y la repite ante errores transitorios o de conexión.

        Antes de cada reintento, si hay `resolver`, se consulta si un intento anterior ya se
        confirmó (error ambiguo): si devuelve algo distinto de None, ese es el resultado.
        """
        espera = self.espera_inicial
        limite = time.monotonic() + self.plazo
        intento = 0
        while intento == 0 or time.monotonic() < limite:
            intento += 1
            try:
                if intento > 1 and resolver is not None:
                    resultado = resolver()
                    if resultado is not None:
                        self.stats.ambiguos_resueltos[paso] += 1
                        return resultado
                return operacion()
            except Exception as e:
                tipo = clasificar(e)
                self.stats.errores[(paso, tipo, describir(e))] += 1
                if tipo == "otro":
                    raise
                if tipo == "conexion" or self._conn is None or self._conn.closed:
                    self.descartar()
                self.stats.reintentos[paso] += 1
                time.sleep(espera * random.uniform(0.5, 1.0))
                espera = min(espera * 2, self.espera_maxima)
        self.stats.abandonadas[paso] += 1
        raise AgotoReintentos(paso)

    # --- Consultar una petición ----------------------------------------------------------------

    def estado(self, request_id: UUID) -> str | None:
        fila = self.conn.execute(SQL["find_request"], {"request_id": request_id}).fetchone()
        return fila[0] if fila else None

    # --- Paso 2: reserva, apertura del período y rechazo ---------------------------------------

    def reservar(self, p: Peticion, latency_ms: int = 0) -> bool:
        """True si quedó reservada; False si el presupuesto no alcanza (queda rejected_budget)."""

        def resolver():
            estado = self.estado(p.request_id)
            return None if estado is None else estado != "rejected_budget"

        def operacion():
            c = self.conn
            try:
                if c.execute(SQL["reserve"], p.params()).fetchone():
                    return True
                c.execute(SQL["open_period"], p.params())
                if c.execute(SQL["reserve"], p.params()).fetchone():
                    return True
                c.execute(SQL["reject"], p.params(latency_ms=latency_ms))
                return False
            except errors.UniqueViolation:
                # 23505 en request_logs_pkey: un intento anterior ya se confirmó (contrato).
                return resolver()

        return self.con_reintentos("reserva", operacion, resolver)

    # --- Paso 4a: cierre en una transacción ----------------------------------------------------

    def cerrar(
        self,
        p: Peticion,
        *,
        provider: str,
        model: str,
        prompt_tokens: int,
        completion_tokens: int,
        cost: Decimal,
        attempts: int,
        latency_ms: int,
        messages: list,
        response: str,
    ) -> bool:
        """True si este llamado cerró la petición; False si ya estaba cerrada (reintento)."""
        params = p.params(
            provider=provider,
            model=model,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            cost=cost,
            attempts=attempts,
            latency_ms=latency_ms,
            messages=Jsonb(messages),
            response=response,
        )

        def operacion():
            with self.conn.transaction():
                if self.conn.execute(SQL["settle"], params).fetchone() is None:
                    raise psycopg.Rollback()  # 0 filas: el cierre anterior ya se confirmó
                self.conn.execute(SQL["settle_payload"], params)
                return True
            return False

        # Tras un error ambiguo no hace falta consultar antes: si el cierre anterior se confirmó,
        # la sentencia (1) devuelve 0 filas y el reintento termina en False.
        return self.con_reintentos("cierre", operacion)

    # --- Paso 4b: liberación -------------------------------------------------------------------

    def liberar(self, p: Peticion, *, attempts: int, latency_ms: int, error: str) -> bool:
        """True si este llamado liberó la reserva; False si ya no estaba en reserved."""
        params = p.params(attempts=attempts, latency_ms=latency_ms, error=error)
        return self.con_reintentos(
            "liberacion", lambda: self.conn.execute(SQL["release"], params).fetchone() is not None
        )
