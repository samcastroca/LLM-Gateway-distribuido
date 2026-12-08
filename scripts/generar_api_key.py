"""Crea, revoca y lista las API keys de los equipos (issue #8).

Cada clave se imprime una sola vez. En la base queda solo su SHA-256 (`api_keys.key_hash`) y un
prefijo no secreto para reconocerla al revocarla (`api_keys.key_prefix`). Contrato:
docs/modelo-datos.md.

Desde la raíz del repo, con el clúster levantado y el seed aplicado:

    uv run --directory scripts generar_api_key.py crear soporte
    uv run --directory scripts generar_api_key.py listar [equipo]
    uv run --directory scripts generar_api_key.py revocar sk-gw-AbCdEfGh

`crear` escribe la clave sola en stdout y los avisos en stderr, así se puede capturar:
`API_KEY=$(uv run --directory scripts generar_api_key.py crear soporte)`.
"""

import argparse
import hashlib
import os
import secrets
import sys
from datetime import UTC

import psycopg

PREFIJO = "sk-gw-"
# key_prefix guarda el prefijo fijo y los 8 primeros caracteres aleatorios: alcanza para
# distinguir las claves y deja 208 de los 256 bits aleatorios sin revelar.
LARGO_PREFIJO = len(PREFIJO) + 8
BYTES_ALEATORIOS = 32


class ErrorDeUso(Exception):
    """Error del operador (equipo o clave inexistente); se informa sin traza."""


def nueva_clave() -> str:
    """Clave nueva: el prefijo fijo y 256 bits aleatorios en base64 url-safe (43 caracteres)."""
    return PREFIJO + secrets.token_urlsafe(BYTES_ALEATORIOS)


def hash_de(clave: str) -> str:
    """SHA-256 de la clave completa en hexadecimal minúscula: el `key_hash` del contrato."""
    return hashlib.sha256(clave.encode("utf-8")).hexdigest()


def prefijo_de(clave: str) -> str:
    return clave[:LARGO_PREFIJO]


def crear(conn: psycopg.Connection, equipo: str) -> None:
    with conn.transaction():
        fila = conn.execute("SELECT team_id FROM teams WHERE name = %s", (equipo,)).fetchone()
        if fila is None:
            nombres = [n for (n,) in conn.execute("SELECT name FROM teams ORDER BY name")]
            raise ErrorDeUso(
                f"no existe el equipo {equipo!r}. Equipos: {', '.join(nombres) or '(ninguno)'}. "
                "¿Se aplicó db/seed.sql?"
            )
        clave = nueva_clave()
        conn.execute(
            "INSERT INTO api_keys (key_hash, team_id, key_prefix) VALUES (%s, %s, %s)",
            (hash_de(clave), fila[0], prefijo_de(clave)),
        )
    # Se imprime después del COMMIT: nunca se muestra una clave que no quedó guardada.
    print(clave)
    print(
        f"Clave del equipo {equipo} (prefijo {prefijo_de(clave)}). Se muestra solo esta vez: "
        "guárdala ahora. En la base queda únicamente su hash.",
        file=sys.stderr,
    )


def revocar(conn: psycopg.Connection, clave_o_prefijo: str) -> None:
    # Con la clave completa se busca por hash (lectura por PK); con el prefijo se recorre
    # api_keys, que tiene una fila por clave emitida.
    if len(clave_o_prefijo) > LARGO_PREFIJO:
        condicion, valor = "k.key_hash = %s", hash_de(clave_o_prefijo)
    else:
        condicion, valor = "k.key_prefix = %s", clave_o_prefijo
    filas = conn.execute(
        "SELECT k.key_hash, k.key_prefix, k.status, k.revoked_at, t.name "
        "FROM api_keys k JOIN teams t USING (team_id) WHERE " + condicion,
        (valor,),
    ).fetchall()
    if not filas:
        raise ErrorDeUso(f"no hay ninguna clave {clave_o_prefijo!r}. Ver: listar")
    if len(filas) > 1:
        raise ErrorDeUso(
            f"{len(filas)} claves comparten el prefijo {clave_o_prefijo!r}: revocar con la clave "
            "completa"
        )
    key_hash, prefijo, estado, revocada_en, equipo = filas[0]
    if estado == "revoked":
        print(f"La clave {prefijo} de {equipo} ya estaba revocada ({_fecha(revocada_en)}).")
        return
    conn.execute(
        "UPDATE api_keys SET status = 'revoked', revoked_at = now() "
        "WHERE key_hash = %s AND status = 'active'",
        (key_hash,),
    )
    print(f"Clave {prefijo} de {equipo} revocada: el gateway ya no la acepta.")


def listar(conn: psycopg.Connection, equipo: str | None) -> None:
    filas = conn.execute(
        "SELECT t.name, k.key_prefix, k.status, k.created_at, k.revoked_at "
        "FROM api_keys k JOIN teams t USING (team_id) "
        "WHERE %(equipo)s::text IS NULL OR t.name = %(equipo)s "
        "ORDER BY t.name, k.created_at",
        {"equipo": equipo},
    ).fetchall()
    if not filas:
        print("No hay claves" + (f" del equipo {equipo}." if equipo else "."))
        return
    print(f"{'equipo':22} {'prefijo':15} {'estado':8} {'creada (UTC)':17} revocada (UTC)")
    for nombre, prefijo, estado, creada, revocada in filas:
        print(f"{nombre:22} {prefijo:15} {estado:8} {_fecha(creada):17} {_fecha(revocada)}")


def _fecha(momento) -> str:
    return momento.astimezone(UTC).strftime("%Y-%m-%d %H:%M") if momento else ""


def parsear(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="generar_api_key.py",
        description="Crea, revoca y lista las API keys de los equipos. La base guarda el hash.",
    )
    p.add_argument("--host", default="127.0.0.1", help="host de YSQL (por defecto, 127.0.0.1)")
    p.add_argument(
        "--port",
        type=int,
        default=int(os.environ.get("HAPROXY_YSQL_PORT", "15433")),
        help="puerto de YSQL: HAProxy del clúster (HAPROXY_YSQL_PORT, 15433) o 5434 para yb-dev",
    )
    sub = p.add_subparsers(dest="comando", required=True)
    c = sub.add_parser("crear", help="crea una clave para un equipo y la imprime una sola vez")
    c.add_argument("equipo", help="nombre del equipo (teams.name), p. ej. soporte")
    r = sub.add_parser("revocar", help="revoca una clave por su prefijo o completa")
    r.add_argument("clave", metavar="clave-o-prefijo", help="p. ej. sk-gw-AbCdEfGh")
    li = sub.add_parser("listar", help="lista las claves (prefijo y estado, nunca la clave)")
    li.add_argument("equipo", nargs="?", help="solo las de este equipo")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parsear(sys.argv[1:] if argv is None else argv)
    try:
        conn = psycopg.connect(
            host=args.host,
            port=args.port,
            dbname=os.environ.get("DB_NAME", "yugabyte"),
            user=os.environ.get("DB_USER", "yugabyte"),
            password=os.environ.get("DB_PASSWORD", "yugabyte"),
            connect_timeout=5,
            autocommit=True,
        )
    except psycopg.OperationalError as e:
        print(f"error: no se pudo conectar a {args.host}:{args.port}: {e}".strip(), file=sys.stderr)
        return 2
    try:
        with conn:
            if args.comando == "crear":
                crear(conn, args.equipo)
            elif args.comando == "revocar":
                revocar(conn, args.clave)
            else:
                listar(conn, args.equipo)
    except ErrorDeUso as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
