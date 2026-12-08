"""JSON mínimo que cumple un JSON Schema (#60): lo que responde el mock con response_format.

Cubre lo que generan Pydantic y LangChain: $ref a $defs, anyOf/oneOf/allOf, enum, const, default,
tipos simples, objetos (todas sus propiedades) y arreglos (minItems elementos). No es un validador.
"""

from typing import Any

TEXTO = "simulada"


def ejemplo(schema: dict[str, Any], raiz: dict[str, Any] | None = None) -> Any:
    raiz = raiz if raiz is not None else schema
    if "$ref" in schema:
        # Solo referencias locales: "#/$defs/Nombre" o "#/definitions/Nombre".
        destino: Any = raiz
        for parte in schema["$ref"].lstrip("#/").split("/"):
            destino = destino[parte]
        return ejemplo(destino, raiz)
    if "const" in schema:
        return schema["const"]
    if "default" in schema:
        return schema["default"]
    if schema.get("enum"):
        return schema["enum"][0]
    for combinador in ("anyOf", "oneOf"):
        if opciones := schema.get(combinador):
            no_nulas = [o for o in opciones if o.get("type") != "null"]
            return ejemplo((no_nulas or opciones)[0], raiz)
    if partes := schema.get("allOf"):
        resultado: dict[str, Any] = {}
        for parte in partes:
            valor = ejemplo(parte, raiz)
            if isinstance(valor, dict):
                resultado |= valor
        return resultado

    tipo = schema.get("type")
    if isinstance(tipo, list):
        tipo = next((t for t in tipo if t != "null"), "null")
    if tipo == "object" or (tipo is None and "properties" in schema):
        return {nombre: ejemplo(sub, raiz) for nombre, sub in schema.get("properties", {}).items()}
    if tipo == "array":
        items = schema.get("items", {})
        return [ejemplo(items, raiz) for _ in range(schema.get("minItems", 0))]
    return {
        "string": TEXTO,
        "integer": max(0, schema.get("minimum", 0)),
        "number": max(0, schema.get("minimum", 0)),
        "boolean": False,
        "null": None,
    }.get(tipo, TEXTO)
