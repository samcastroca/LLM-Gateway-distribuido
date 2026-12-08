"""Alias lógicos que piden los clientes → (proveedor, modelo real) (docs/contrato-api.md).

Los nombres de modelo coinciden con model_prices (db/seed.sql). La cadena de varios proveedores
por alias, con conmutación, llega en #16.
"""

ALIASES: dict[str, tuple[str, str]] = {
    "mock": ("mock", "mock-1"),
}
