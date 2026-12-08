"""Tests de generar_api_key.py.

Los unitarios no necesitan base. Los de integración crean la base `prueba_api_keys`, le aplican
db/schema.sql y db/seed.sql y corren el script de punta a punta; solo se ejecutan con
YSQL_PRUEBAS_PORT definido (15433 para el clúster vía HAProxy, 5434 para yb-dev):

    YSQL_PRUEBAS_PORT=15433 uv run pytest
"""

import hashlib
import os
import re
from pathlib import Path

import psycopg
import pytest

import generar_api_key as g

RAIZ = Path(__file__).resolve().parents[2]
PUERTO = os.environ.get("YSQL_PRUEBAS_PORT")
BASE = "prueba_api_keys"
AUTENTICAR = "SELECT team_id FROM api_keys WHERE key_hash = %(key_hash)s AND status = 'active'"


# --- Unitarios -------------------------------------------------------------------------------


def test_la_clave_tiene_el_prefijo_y_256_bits_url_safe():
    clave = g.nueva_clave()
    assert re.fullmatch(r"sk-gw-[A-Za-z0-9_-]{43}", clave)


def test_cada_clave_es_distinta():
    assert len({g.nueva_clave() for _ in range(1000)}) == 1000


def test_el_hash_es_sha256_hexadecimal_minuscula_de_la_clave_completa():
    assert g.hash_de("abc") == ("ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad")
    clave = g.nueva_clave()
    assert g.hash_de(clave) == hashlib.sha256(clave.encode()).hexdigest()
    assert re.fullmatch(r"[0-9a-f]{64}", g.hash_de(clave))  # el CHECK de api_keys


def test_el_prefijo_es_el_comienzo_de_la_clave_y_no_la_revela():
    clave = g.nueva_clave()
    prefijo = g.prefijo_de(clave)
    assert len(prefijo) == 14 and clave.startswith(prefijo) and prefijo.startswith("sk-gw-")
    assert len(clave) - len(prefijo) == 35  # quedan ocultos 208 de los 256 bits


def test_parsear_los_tres_comandos():
    assert g.parsear(["crear", "soporte"]).equipo == "soporte"
    assert g.parsear(["revocar", "sk-gw-AbCdEfGh"]).clave == "sk-gw-AbCdEfGh"
    assert g.parsear(["listar"]).equipo is None
    assert g.parsear(["--port", "5434", "listar", "marketing"]).port == 5434


def test_sin_comando_falla():
    with pytest.raises(SystemExit):
        g.parsear([])


# --- Integración (con base) ------------------------------------------------------------------

con_base = pytest.mark.skipif(not PUERTO, reason="sin YSQL_PRUEBAS_PORT: no hay base")


def _conectar(dbname):
    return psycopg.connect(
        host="127.0.0.1",
        port=int(PUERTO),
        dbname=dbname,
        user="yugabyte",
        password="yugabyte",
        autocommit=True,
        connect_timeout=5,
    )


@pytest.fixture(scope="module")
def base():
    with _conectar("yugabyte") as admin:
        admin.execute(f"DROP DATABASE IF EXISTS {BASE}")
        admin.execute(f"CREATE DATABASE {BASE}")
    with _conectar(BASE) as conn:
        conn.execute((RAIZ / "db" / "schema.sql").read_text(encoding="utf-8"))
        conn.execute((RAIZ / "db" / "seed.sql").read_text(encoding="utf-8"))
        yield conn
    with _conectar("yugabyte") as admin:
        admin.execute(f"DROP DATABASE IF EXISTS {BASE}")


@pytest.fixture
def correr(base, monkeypatch, capsys):
    monkeypatch.setenv("DB_NAME", BASE)

    def _correr(*args):
        codigo = g.main(["--port", PUERTO, *args])
        salida = capsys.readouterr()
        return codigo, salida.out, salida.err

    return _correr


@con_base
def test_crear_imprime_la_clave_y_la_base_guarda_solo_su_hash(base, correr):
    codigo, out, err = correr("crear", "soporte")
    clave = out.strip()
    assert codigo == 0 and re.fullmatch(r"sk-gw-[A-Za-z0-9_-]{43}", clave)
    assert clave not in err  # el aviso de stderr no repite la clave

    fila = base.execute(
        "SELECT k.key_hash, k.key_prefix, k.status, k.revoked_at, t.name "
        "FROM api_keys k JOIN teams t USING (team_id) WHERE k.key_hash = %s",
        (g.hash_de(clave),),
    ).fetchone()
    assert fila == (g.hash_de(clave), clave[:14], "active", None, "soporte")
    # La clave no aparece en ninguna columna de ninguna fila.
    assert not any(clave in str(v) for r in base.execute("SELECT * FROM api_keys") for v in r)
    # La base calcula el mismo hash que el script: el gateway (#9) puede usar cualquiera de los dos.
    assert base.execute(
        "SELECT encode(sha256(convert_to(%s, 'UTF8')), 'hex')", (clave,)
    ).fetchone()[0] == g.hash_de(clave)
    # La sentencia de autenticación del contrato la acepta.
    assert base.execute(AUTENTICAR, {"key_hash": g.hash_de(clave)}).fetchone() is not None


@con_base
def test_revocar_por_prefijo_deja_la_clave_revocada(base, correr):
    clave = correr("crear", "marketing")[1].strip()
    codigo, out, _ = correr("revocar", g.prefijo_de(clave))
    assert codigo == 0 and "revocada" in out

    estado, revocada_en = base.execute(
        "SELECT status, revoked_at FROM api_keys WHERE key_hash = %s", (g.hash_de(clave),)
    ).fetchone()
    assert estado == "revoked" and revocada_en is not None
    assert base.execute(AUTENTICAR, {"key_hash": g.hash_de(clave)}).fetchone() is None

    # Revocar otra vez no cambia nada.
    codigo, out, _ = correr("revocar", clave)
    assert codigo == 0 and "ya estaba revocada" in out
    assert (
        base.execute(
            "SELECT revoked_at FROM api_keys WHERE key_hash = %s", (g.hash_de(clave),)
        ).fetchone()[0]
        == revocada_en
    )


@con_base
def test_revocar_con_la_clave_completa(base, correr):
    clave = correr("crear", "herramientas-internas")[1].strip()
    assert correr("revocar", clave)[0] == 0
    assert base.execute(AUTENTICAR, {"key_hash": g.hash_de(clave)}).fetchone() is None


@con_base
def test_listar_muestra_prefijos_y_nunca_claves(correr):
    clave = correr("crear", "soporte")[1].strip()
    codigo, out, _ = correr("listar", "soporte")
    assert codigo == 0 and g.prefijo_de(clave) in out and clave not in out
    assert "marketing" not in out


@con_base
def test_errores_del_operador(correr):
    codigo, out, err = correr("crear", "no-existe")
    assert codigo == 1 and out == "" and "herramientas-internas" in err
    assert correr("revocar", "sk-gw-ZZZZZZZZ")[0] == 1


def test_sin_base_sale_con_codigo_2(monkeypatch, capsys):
    assert g.main(["--port", "1", "listar"]) == 2
    assert "no se pudo conectar" in capsys.readouterr().err
