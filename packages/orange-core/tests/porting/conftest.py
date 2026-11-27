"""Helpers for the porting tests (plan D1′): repository paths and a JSON Schema checker.

The schemas ported from AI-Scientist-v3 are JSON Schema draft-07. When the ``jsonschema`` package is
installed the tests use it (``Draft7Validator``); otherwise they fall back to :class:`MiniValidator`,
a small validator for exactly the draft-07 keywords the ported schemas use, plus a structural
meta-check (:func:`structural_schema_errors`). Both paths run the same positive and negative cases.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[4]
THIRD_PARTY = REPO_ROOT / "third_party"
SCHEMAS_THIRD_PARTY = REPO_ROOT / "schemas" / "third_party"
PORTING_DOCS = REPO_ROOT / "docs" / "porting"

DRAFT7 = "http://json-schema.org/draft-07/schema#"

_ANNOTATIONS = frozenset(
    {"$schema", "$id", "$comment", "title", "description", "examples", "default", "definitions", "$defs"}
)
_SUPPORTED = frozenset(
    {
        "$ref", "type", "enum", "const", "properties", "required", "additionalProperties",
        "propertyNames", "items", "minItems", "maxItems", "contains", "minLength", "maxLength",
        "pattern", "minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "allOf", "anyOf",
        "oneOf", "not", "if", "then", "else",
    }
)  # fmt: skip
_TYPES = frozenset({"null", "boolean", "object", "array", "number", "integer", "string"})


def _is_number(value: Any) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def _type_ok(value: Any, name: str) -> bool:
    if name == "null":
        return value is None
    if name == "boolean":
        return isinstance(value, bool)
    if name == "object":
        return isinstance(value, dict)
    if name == "array":
        return isinstance(value, list)
    if name == "string":
        return isinstance(value, str)
    if name == "number":
        return _is_number(value)
    if name == "integer":
        return _is_number(value) and (isinstance(value, int) or (math.isfinite(value) and value.is_integer()))
    raise ValueError(f"unknown type {name!r}")


def _json_equal(a: Any, b: Any) -> bool:
    """JSON equality: booleans are not numbers; 1 == 1.0."""
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a == b
    if _is_number(a) and _is_number(b):
        return a == b
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(_json_equal(a[k], b[k]) for k in a)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(_json_equal(x, y) for x, y in zip(a, b, strict=True))
    return type(a) is type(b) and a == b


def _resolve(root: dict[str, Any], ref: str) -> Any:
    if not ref.startswith("#"):
        raise ValueError(f"only local $ref is supported, got {ref!r}")
    node: Any = root
    for part in [p for p in ref[1:].split("/") if p]:
        node = node[part.replace("~1", "/").replace("~0", "~")]
    return node


class MiniValidator:
    """Validates an instance against a draft-07 schema that uses only :data:`_SUPPORTED` keywords."""

    def __init__(self, schema: dict[str, Any]):
        self.root = schema

    def errors(self, instance: Any) -> list[str]:
        out: list[str] = []
        self._check(self.root, instance, "$", out)
        return out

    def _check(self, schema: Any, value: Any, path: str, out: list[str]) -> None:
        if schema is True:
            return
        if schema is False:
            out.append(f"{path}: not allowed")
            return
        unknown = set(schema) - _SUPPORTED - _ANNOTATIONS
        if unknown:
            raise ValueError(f"MiniValidator does not support {sorted(unknown)} at {path}")
        if "$ref" in schema:  # draft-07: siblings of $ref are ignored
            self._check(_resolve(self.root, schema["$ref"]), value, path, out)
            return
        if "type" in schema:
            names = schema["type"] if isinstance(schema["type"], list) else [schema["type"]]
            if not any(_type_ok(value, n) for n in names):
                out.append(f"{path}: expected type {names}, got {type(value).__name__}")
                return
        if "enum" in schema and not any(_json_equal(value, e) for e in schema["enum"]):
            out.append(f"{path}: {value!r} not in enum")
        if "const" in schema and not _json_equal(value, schema["const"]):
            out.append(f"{path}: {value!r} != const {schema['const']!r}")
        if _is_number(value):
            if "minimum" in schema and value < schema["minimum"]:
                out.append(f"{path}: {value} < minimum {schema['minimum']}")
            if "maximum" in schema and value > schema["maximum"]:
                out.append(f"{path}: {value} > maximum {schema['maximum']}")
            if "exclusiveMinimum" in schema and value <= schema["exclusiveMinimum"]:
                out.append(f"{path}: {value} <= exclusiveMinimum {schema['exclusiveMinimum']}")
            if "exclusiveMaximum" in schema and value >= schema["exclusiveMaximum"]:
                out.append(f"{path}: {value} >= exclusiveMaximum {schema['exclusiveMaximum']}")
        if isinstance(value, str):
            if "minLength" in schema and len(value) < schema["minLength"]:
                out.append(f"{path}: shorter than {schema['minLength']}")
            if "maxLength" in schema and len(value) > schema["maxLength"]:
                out.append(f"{path}: longer than {schema['maxLength']}")
            if "pattern" in schema and not re.search(schema["pattern"], value):
                out.append(f"{path}: {value!r} does not match {schema['pattern']!r}")
        if isinstance(value, list):
            if "minItems" in schema and len(value) < schema["minItems"]:
                out.append(f"{path}: fewer than {schema['minItems']} items")
            if "maxItems" in schema and len(value) > schema["maxItems"]:
                out.append(f"{path}: more than {schema['maxItems']} items")
            if "items" in schema:
                for i, item in enumerate(value):
                    self._check(schema["items"], item, f"{path}[{i}]", out)
            if "contains" in schema and not any(not self._sub(schema["contains"], item) for item in value):
                out.append(f"{path}: no item matches 'contains'")
        if isinstance(value, dict):
            for key in schema.get("required", []):
                if key not in value:
                    out.append(f"{path}: missing required {key!r}")
            props = schema.get("properties", {})
            for key, item in value.items():
                if "propertyNames" in schema:
                    self._check(schema["propertyNames"], key, f"{path}.<name {key!r}>", out)
                if key in props:
                    self._check(props[key], item, f"{path}.{key}", out)
                elif "additionalProperties" in schema:
                    self._check(schema["additionalProperties"], item, f"{path}.{key}", out)
        for sub in schema.get("allOf", []):
            self._check(sub, value, path, out)
        if "anyOf" in schema and all(self._sub(s, value) for s in schema["anyOf"]):
            out.append(f"{path}: matches none of anyOf")
        if "oneOf" in schema:
            matches = sum(1 for s in schema["oneOf"] if not self._sub(s, value))
            if matches != 1:
                out.append(f"{path}: matches {matches} of oneOf (exactly 1 required)")
        if "not" in schema and not self._sub(schema["not"], value):
            out.append(f"{path}: matches 'not'")
        if "if" in schema:
            branch = "then" if not self._sub(schema["if"], value) else "else"
            if branch in schema:
                self._check(schema[branch], value, path, out)

    def _sub(self, schema: Any, value: Any) -> list[str]:
        out: list[str] = []
        self._check(schema, value, "", out)
        return out


def structural_schema_errors(schema: Any) -> list[str]:
    """Meta-check used when ``jsonschema`` is not installed: known draft-07 keywords only, valid
    ``type`` names, ``required`` lists of unique strings, compilable patterns, resolvable ``$ref``s."""
    errors: list[str] = []
    if not isinstance(schema, dict):
        return ["root schema must be an object"]
    if schema.get("$schema") != DRAFT7:
        errors.append(f"$schema must be {DRAFT7}")

    def walk(node: Any, path: str) -> None:
        if isinstance(node, bool):
            return
        if not isinstance(node, dict):
            errors.append(f"{path}: schema must be an object or boolean")
            return
        unknown = set(node) - _SUPPORTED - _ANNOTATIONS
        if unknown:
            errors.append(f"{path}: unknown keywords {sorted(unknown)}")
        if "type" in node:
            names = node["type"] if isinstance(node["type"], list) else [node["type"]]
            if not names or any(n not in _TYPES for n in names):
                errors.append(f"{path}: invalid type {node['type']!r}")
        if "required" in node:
            req = node["required"]
            if (
                not isinstance(req, list)
                or not all(isinstance(r, str) for r in req)
                or len(set(req)) != len(req)
            ):
                errors.append(f"{path}: required must be a list of unique strings")
        if "enum" in node and (not isinstance(node["enum"], list) or not node["enum"]):
            errors.append(f"{path}: enum must be a non-empty list")
        if "pattern" in node:
            try:
                re.compile(node["pattern"])
            except (re.error, TypeError) as exc:
                errors.append(f"{path}: pattern does not compile: {exc}")
        for key in ("minItems", "maxItems", "minLength", "maxLength"):
            if key in node and not (
                isinstance(node[key], int) and not isinstance(node[key], bool) and node[key] >= 0
            ):
                errors.append(f"{path}: {key} must be a non-negative integer")
        for key in ("minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum"):
            if key in node and not _is_number(node[key]):
                errors.append(f"{path}: {key} must be a number")
        if "$ref" in node:
            try:
                _resolve(schema, node["$ref"])
            except (KeyError, TypeError, ValueError) as exc:
                errors.append(f"{path}: unresolvable $ref {node['$ref']!r} ({exc})")
        for key in ("properties", "definitions", "$defs"):
            for name, sub in (node.get(key) or {}).items():
                walk(sub, f"{path}.{key}.{name}")
        for key in (
            "items",
            "additionalProperties",
            "propertyNames",
            "contains",
            "not",
            "if",
            "then",
            "else",
        ):
            if key in node and not isinstance(node[key], bool):
                walk(node[key], f"{path}.{key}")
        for key in ("allOf", "anyOf", "oneOf"):
            if key in node:
                if not isinstance(node[key], list) or not node[key]:
                    errors.append(f"{path}: {key} must be a non-empty list")
                    continue
                for i, sub in enumerate(node[key]):
                    walk(sub, f"{path}.{key}[{i}]")

    walk(schema, "$")
    return errors


try:  # optional dependency; not in the lock file at the time of writing
    import jsonschema as _jsonschema
except ImportError:  # pragma: no cover - depends on the environment
    _jsonschema = None

HAVE_JSONSCHEMA = _jsonschema is not None


def schema_errors(schema: dict[str, Any]) -> list[str]:
    """Problems with ``schema`` itself (meta-validation)."""
    errors = structural_schema_errors(schema)
    if _jsonschema is not None:
        try:
            _jsonschema.Draft7Validator.check_schema(schema)
        except _jsonschema.SchemaError as exc:
            errors.append(f"jsonschema: {exc.message}")
    return errors


def instance_errors(schema: dict[str, Any], instance: Any) -> list[str]:
    """Validation errors of ``instance`` (``jsonschema`` when installed, else :class:`MiniValidator`).
    Both are run when ``jsonschema`` is available, and must agree on validity."""
    mini = MiniValidator(schema).errors(instance)
    if _jsonschema is None:
        return mini
    full = [e.message for e in _jsonschema.Draft7Validator(schema).iter_errors(instance)]
    assert bool(full) == bool(mini), f"validators disagree: jsonschema={full} mini={mini}"
    return full


@pytest.fixture
def validate() -> Callable[[dict[str, Any], Any], list[str]]:
    return instance_errors


@pytest.fixture
def check_schema() -> Callable[[dict[str, Any]], list[str]]:
    return schema_errors
