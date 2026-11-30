from __future__ import annotations

from ..protocol_schema import validate_safe_schema


def _type_ok(expected, value):
    types = {
        "object": dict,
        "array": (list, tuple),
        "string": str,
        "boolean": bool,
        "integer": int,
        "number": (int, float),
        "null": type(None),
    }
    if expected == "integer" and isinstance(value, bool):
        return False
    if expected == "number" and isinstance(value, bool):
        return False
    python_type = types.get(expected)
    return python_type is not None and isinstance(value, python_type)


def _validate(schema, value, path):
    expected = schema.get("type")
    if isinstance(expected, str) and not _type_ok(expected, value):
        raise ValueError("type_mismatch:" + path)
    if isinstance(value, dict):
        properties = schema.get("properties") or {}
        required = schema.get("required") or []
        missing = [key for key in required if key not in value]
        if missing:
            raise ValueError("required_missing:" + path + ":" + ",".join(missing))
        if schema.get("additionalProperties") is False:
            unknown = sorted(set(value) - set(properties))
            if unknown:
                raise ValueError("additional_property_forbidden:" + path + ":" + ",".join(unknown))
        for key, item in value.items():
            if key in properties:
                _validate(properties[key], item, path + "." + str(key))
    if isinstance(value, (list, tuple)):
        limit = schema.get("maxItems")
        if limit is not None and len(value) > int(limit):
            raise ValueError("array_too_long:" + path)
        item_schema = schema.get("items")
        if isinstance(item_schema, dict):
            for index, item in enumerate(value):
                _validate(item_schema, item, path + "[" + str(index) + "]")
    if isinstance(value, str):
        if len(value) > int(schema.get("maxLength", len(value))):
            raise ValueError("string_too_long:" + path)
        if "pattern" in schema:
            import re
            if re.fullmatch(str(schema["pattern"]), value) is None:
                raise ValueError("pattern_mismatch:" + path)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            raise ValueError("minimum_violation:" + path)
        if "maximum" in schema and value > schema["maximum"]:
            raise ValueError("maximum_violation:" + path)
    if "enum" in schema and value not in schema["enum"]:
        raise ValueError("enum_mismatch:" + path)


def validate_tool_value(schema, value, label="input"):
    if not schema:
        return value
    validate_safe_schema(schema)
    try:
        _validate(schema, value, label)
    except ValueError as exc:
        code = "output_schema_invalid" if label == "output" else "input_schema_invalid"
        raise ValueError(code) from exc
    return value


__all__ = ["validate_tool_value"]
