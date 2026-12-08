"""Alias lógicos que piden los clientes → cadena de (proveedor, modelo real) (docs/contrato-api.md).

El gateway prueba los eslabones en orden: si uno falla (error, timeout, sin clave), pasa al
siguiente. Los nombres de modelo son los de model_prices (db/seed.sql), con los que se cobra.
"""

ALIASES: dict[str, list[tuple[str, str]]] = {
    # Nube primero; si falla, el modelo local; si todo falla, el simulado.
    "chat-default": [
        ("gemini", "gemini-3.5-flash-lite"),
        ("ollama", "llama3.2:1b"),
        ("mock", "mock-1"),
    ],
    "gemini": [("gemini", "gemini-3.5-flash-lite")],
    "ollama": [("ollama", "llama3.2:1b")],
    "mock": [("mock", "mock-1")],  # pruebas de carga: sin costo real ni dependencias
}
