"""Sentencias de db/queries/, la única fuente del SQL (contrato: docs/modelo-datos.md).

Se usan tal cual: el hint de pg_hint_plan de la primera línea debe quedar primero. En la imagen,
db/queries/ se copia junto a gateway/ con la misma disposición que en el repo.
"""

from pathlib import Path

QUERIES_DIR = Path(__file__).resolve().parents[2] / "db" / "queries"
REQUIRED = (
    "authenticate",
    "model_price",
    "reserve",
    "open_period",
    "reject",
    "settle",
    "settle_payload",
    "release",
    "cache_lookup",
    "cache_store",
)

SQL: dict[str, str] = {p.stem: p.read_text(encoding="utf-8") for p in QUERIES_DIR.glob("*.sql")}

_missing = [name for name in REQUIRED if name not in SQL]
if _missing:
    raise RuntimeError(f"Faltan sentencias en {QUERIES_DIR}: {', '.join(_missing)}")
