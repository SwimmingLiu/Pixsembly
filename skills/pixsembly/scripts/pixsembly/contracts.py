"""Schema and atomic-file contracts shared by the Pixsembly CLI."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any, Mapping


class ContractError(ValueError):
    """Raised when a persisted Pixsembly record violates its Schema."""


SCHEMA_VERSION = "2.0"
SCHEMA_DIR = Path(__file__).resolve().parents[2] / "schemas"


def _reject_json_constant(value: str) -> Any:
    raise ValueError(f"JSON constants are not allowed: {value}")


def canonical_json(value: Any) -> bytes:
    try:
        return json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise ContractError("value is not valid JSON") from exc


def read_json(path: Path) -> Any:
    try:
        with path.open("r", encoding="utf-8") as stream:
            return json.load(stream, parse_constant=_reject_json_constant)
    except (OSError, ValueError) as exc:
        raise ContractError(f"cannot read JSON: {path}") from exc


def atomic_write_json(path: Path, value: Any) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = canonical_json(value) + b"\n"
    temporary_name: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb", dir=path.parent, prefix=f".{path.name}.", delete=False
        ) as temporary:
            temporary_name = temporary.name
            temporary.write(data)
            temporary.flush()
            os.fsync(temporary.fileno())
        os.replace(temporary_name, path)
        temporary_name = None
        try:
            directory_fd = os.open(path.parent, os.O_RDONLY)
        except OSError:
            directory_fd = None
        if directory_fd is not None:
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
    finally:
        if temporary_name:
            try:
                os.unlink(temporary_name)
            except FileNotFoundError:
                pass


def atomic_write_bytes(path: Path, data: bytes) -> None:
    if not isinstance(data, bytes):
        raise ContractError("atomic byte writes require bytes")
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_name: str | None = None
    try:
        with tempfile.NamedTemporaryFile(mode="wb", dir=path.parent, prefix=f".{path.name}.", delete=False) as temporary:
            temporary_name = temporary.name
            temporary.write(data)
            temporary.flush()
            os.fsync(temporary.fileno())
        os.replace(temporary_name, path)
        temporary_name = None
        try:
            directory_fd = os.open(path.parent, os.O_RDONLY)
        except OSError:
            directory_fd = None
        if directory_fd is not None:
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
    finally:
        if temporary_name:
            try:
                os.unlink(temporary_name)
            except FileNotFoundError:
                pass


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    try:
        with Path(path).open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
    except OSError as exc:
        raise ContractError(f"cannot hash file: {path}") from exc
    return "sha256:" + digest.hexdigest()


def _type_matches(value: Any, expected: str | list[str]) -> bool:
    types = [expected] if isinstance(expected, str) else expected
    return any(
        {
            "object": isinstance(value, dict),
            "array": isinstance(value, list),
            "string": isinstance(value, str),
            "integer": isinstance(value, int) and not isinstance(value, bool),
            "number": isinstance(value, (int, float)) and not isinstance(value, bool),
            "boolean": isinstance(value, bool),
            "null": value is None,
        }.get(type_name, False)
        for type_name in types
    )


def _validate(value: Any, schema: Mapping[str, Any], location: str, root_schema: Mapping[str, Any] | None = None) -> None:
    """Validate the subset of Draft 2020-12 used by the public contracts.

    The project deliberately keeps schemas local and small, but the validator
    still handles the keywords that matter at file boundaries.  In
    particular, a schema such as ``{}`` is not treated as a special escape
    hatch for object fields: the schema author must explicitly choose whether
    unknown properties are allowed and what their values may contain.
    """

    if root_schema is None:
        root_schema = schema
    if isinstance(value, float) and not math.isfinite(value):
        raise ContractError(f"{location} contains a non-finite number")
    if "$ref" in schema:
        reference = schema["$ref"]
        if not isinstance(reference, str) or not reference.startswith("#/"):
            raise ContractError(f"{location} uses an unsupported $ref")
        target: Any = root_schema
        for part in reference[2:].split("/"):
            if not isinstance(target, Mapping) or part not in target:
                raise ContractError(f"{location} points to a missing $ref: {reference}")
            target = target[part]
        if not isinstance(target, Mapping):
            raise ContractError(f"{location} $ref target is not a schema")
        merged = dict(target)
        merged.update({key: child for key, child in schema.items() if key != "$ref"})
        _validate(value, merged, location, root_schema)
        return

    for keyword in ("allOf", "anyOf", "oneOf"):
        if keyword not in schema:
            continue
        alternatives = schema[keyword]
        if not isinstance(alternatives, list) or not alternatives:
            raise ContractError(f"{location}.{keyword} must contain schemas")
        matches = 0
        errors: list[str] = []
        for alternative in alternatives:
            try:
                if not isinstance(alternative, Mapping):
                    raise ContractError("alternative is not a schema")
                _validate(value, alternative, location, root_schema)
                matches += 1
            except ContractError as exc:
                errors.append(str(exc))
        if keyword == "allOf" and matches != len(alternatives):
            raise ContractError(f"{location} does not satisfy allOf")
        if keyword == "anyOf" and matches == 0:
            raise ContractError(f"{location} does not satisfy anyOf")
        if keyword == "oneOf" and matches != 1:
            raise ContractError(f"{location} does not satisfy oneOf")
    if "if" in schema:
        if_schema = schema["if"]
        if not isinstance(if_schema, Mapping):
            raise ContractError(f"{location}.if must be a schema")
        condition_matches = True
        try:
            _validate(value, if_schema, location, root_schema)
        except ContractError:
            condition_matches = False
        branch = schema.get("then") if condition_matches else schema.get("else")
        if branch is not None:
            if not isinstance(branch, Mapping):
                raise ContractError(f"{location} conditional branch must be a schema")
            _validate(value, branch, location, root_schema)
    if "not" in schema:
        try:
            if isinstance(schema["not"], Mapping):
                _validate(value, schema["not"], location, root_schema)
        except ContractError:
            pass
        else:
            raise ContractError(f"{location} must not match the schema")

    if "const" in schema and value != schema["const"]:
        raise ContractError(f"{location} must equal {schema['const']!r}")
    if "enum" in schema and value not in schema["enum"]:
        raise ContractError(f"{location} has an unsupported value")
    if "type" in schema and not _type_matches(value, schema["type"]):
        raise ContractError(f"{location} has the wrong type")
    if isinstance(value, str):
        if "minLength" in schema and len(value) < schema["minLength"]:
            raise ContractError(f"{location} is too short")
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            raise ContractError(f"{location} is too long")
        if "pattern" in schema and re.search(schema["pattern"], value) is None:
            raise ContractError(f"{location} has an invalid format")
        if schema.get("format") == "date-time":
            try:
                datetime.fromisoformat(value.replace("Z", "+00:00"))
            except ValueError as exc:
                raise ContractError(f"{location} is not a date-time") from exc
        if schema.get("format") == "uri-reference" and "\x00" in value:
            raise ContractError(f"{location} is not a URI reference")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            raise ContractError(f"{location} is below the minimum")
        if "maximum" in schema and value > schema["maximum"]:
            raise ContractError(f"{location} is above the maximum")
        if "exclusiveMinimum" in schema:
            bound = schema["exclusiveMinimum"]
            if isinstance(bound, bool):
                if bound and "minimum" in schema and value <= schema["minimum"]:
                    raise ContractError(f"{location} must be greater than the minimum")
            elif value <= bound:
                raise ContractError(f"{location} must be greater than exclusiveMinimum")
        if "exclusiveMaximum" in schema:
            bound = schema["exclusiveMaximum"]
            if isinstance(bound, bool):
                if bound and "maximum" in schema and value >= schema["maximum"]:
                    raise ContractError(f"{location} must be less than the maximum")
            elif value >= bound:
                raise ContractError(f"{location} must be less than exclusiveMaximum")
    if isinstance(value, dict):
        required = schema.get("required", [])
        missing = [name for name in required if name not in value]
        if missing:
            raise ContractError(f"{location} is missing {', '.join(missing)}")
        properties = schema.get("properties", {})
        if not isinstance(properties, Mapping):
            raise ContractError(f"{location}.properties must be an object")
        if "minProperties" in schema and len(value) < schema["minProperties"]:
            raise ContractError(f"{location} has too few properties")
        if "maxProperties" in schema and len(value) > schema["maxProperties"]:
            raise ContractError(f"{location} has too many properties")
        if schema.get("additionalProperties") is False:
            unknown = sorted(set(value) - set(properties))
            if unknown:
                raise ContractError(f"{location} has unknown fields: {', '.join(unknown)}")
        additional = schema.get("additionalProperties")
        for name, child_schema in properties.items():
            if name in value:
                if not isinstance(child_schema, Mapping):
                    raise ContractError(f"{location}.{name} has an invalid schema")
                _validate(value[name], child_schema, f"{location}.{name}", root_schema)
        if isinstance(additional, Mapping):
            for name in set(value) - set(properties):
                _validate(value[name], additional, f"{location}.{name}", root_schema)
        if isinstance(schema.get("propertyNames"), Mapping):
            for name in value:
                _validate(name, schema["propertyNames"], f"{location}.propertyNames", root_schema)
        dependent_required = schema.get("dependentRequired")
        if isinstance(dependent_required, Mapping):
            for name, required_names in dependent_required.items():
                if name in value:
                    if not isinstance(required_names, list) or any(not isinstance(item, str) for item in required_names):
                        raise ContractError(f"{location}.dependentRequired is invalid")
                    missing_dependent = [item for item in required_names if item not in value]
                    if missing_dependent:
                        raise ContractError(f"{location} is missing dependent fields: {', '.join(missing_dependent)}")
        unevaluated = schema.get("unevaluatedProperties")
        if unevaluated is False:
            unknown = set(value) - set(properties)
            if unknown and additional is not False and not isinstance(additional, Mapping):
                raise ContractError(f"{location} has unevaluated fields: {', '.join(sorted(unknown))}")
        elif isinstance(unevaluated, Mapping):
            unknown = set(value) - set(properties)
            if additional is not False and not isinstance(additional, Mapping):
                for name in unknown:
                    _validate(value[name], unevaluated, f"{location}.{name}", root_schema)
    if isinstance(value, list):
        if "minItems" in schema and len(value) < schema["minItems"]:
            raise ContractError(f"{location} has too few items")
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            raise ContractError(f"{location} has too many items")
        if schema.get("uniqueItems"):
            seen: set[bytes] = set()
            for item in value:
                encoded = canonical_json(item)
                if encoded in seen:
                    raise ContractError(f"{location} must contain unique items")
                seen.add(encoded)
        if "items" in schema:
            items = schema["items"]
            if isinstance(items, Mapping):
                for index, item in enumerate(value):
                    _validate(item, items, f"{location}[{index}]", root_schema)
            elif isinstance(items, list):
                for index, item in enumerate(value):
                    if index < len(items) and isinstance(items[index], Mapping):
                        _validate(item, items[index], f"{location}[{index}]", root_schema)
        if isinstance(schema.get("contains"), Mapping):
            matches = 0
            for index, item in enumerate(value):
                try:
                    _validate(item, schema["contains"], f"{location}[{index}]", root_schema)
                except ContractError:
                    continue
                matches += 1
            minimum = schema.get("minContains", 1)
            maximum = schema.get("maxContains")
            if matches < minimum or (maximum is not None and matches > maximum):
                raise ContractError(f"{location} does not contain the required matching items")


def validate_document(value: Any, schema_name: str) -> None:
    schema_path = SCHEMA_DIR / schema_name
    schema = read_json(schema_path)
    _validate(value, schema, "$")
