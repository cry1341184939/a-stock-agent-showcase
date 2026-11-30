from __future__ import annotations

from harness.contracts import canonical_json, stable_hash


MAX_SCHEMA_BYTES = 256 * 1024
MAX_SCHEMA_DEPTH = 32
MAX_SCHEMA_NODES = 4096


class SchemaBackendUnavailable(RuntimeError):
    pass


def _walk_schema(node, depth=0, counter=None):
    if counter is None:
        counter = {"nodes": 0}
    if depth > MAX_SCHEMA_DEPTH:
        raise ValueError("schema_depth_exceeded")
    counter["nodes"] += 1
    if counter["nodes"] > MAX_SCHEMA_NODES:
        raise ValueError("schema_node_limit_exceeded")
    if isinstance(node, dict):
        ref = node.get("$ref")
        if ref is not None and not str(ref).startswith("#"):
            raise ValueError("external_schema_ref")
        if "$dynamicRef" in node:
            raise ValueError("dynamic_schema_ref_forbidden")
        if "$recursiveRef" in node:
            raise ValueError("recursive_schema_ref_forbidden")
        for key, value in node.items():
            if not isinstance(key, str):
                raise ValueError("schema_key_must_be_string")
            _walk_schema(value, depth + 1, counter)
        return
    if isinstance(node, list):
        for value in node:
            _walk_schema(value, depth + 1, counter)
        return
    if node is None or isinstance(node, (str, int, float, bool)):
        return
    raise ValueError("schema_must_be_json")


def validate_safe_schema(schema):
    if not isinstance(schema, dict):
        raise ValueError("schema_must_be_object")
    try:
        encoded = canonical_json(schema).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise ValueError("schema_must_be_json") from exc
    if len(encoded) > MAX_SCHEMA_BYTES:
        raise ValueError("schema_size_exceeded")
    _walk_schema(schema)
    return schema


def schema_hash(schema):
    validate_safe_schema(schema)
    return stable_hash(schema)


def validate_instance(schema, value, *, label="input"):
    validate_safe_schema(schema)
    try:
        import jsonschema
    except ImportError as exc:
        raise SchemaBackendUnavailable("jsonschema") from exc
    try:
        jsonschema.Draft202012Validator.check_schema(schema)
        jsonschema.validate(
            instance=value,
            schema=schema,
            cls=jsonschema.Draft202012Validator,
        )
    except Exception as exc:
        code = (
            "output_schema_invalid"
            if label == "output"
            else "input_schema_invalid"
        )
        raise ValueError(code + ":" + type(exc).__name__) from exc
    return value


def require_schema_hash(schema, expected_hash):
    current = schema_hash(schema)
    if expected_hash and current != str(expected_hash):
        raise ValueError("schema_drift_blocked")
    return current


__all__ = [
    "MAX_SCHEMA_BYTES",
    "MAX_SCHEMA_DEPTH",
    "MAX_SCHEMA_NODES",
    "SchemaBackendUnavailable",
    "require_schema_hash",
    "schema_hash",
    "validate_instance",
    "validate_safe_schema",
]
