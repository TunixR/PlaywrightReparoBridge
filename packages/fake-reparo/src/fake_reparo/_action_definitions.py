"""Reparo's rules for the Recovery action definitions a Robot sends, and for the inputs of an action."""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from importlib.resources import files
from typing import Any, Final, cast

from jsonschema import Draft202012Validator, ValidationError
from jsonschema.exceptions import best_match  # pyright: ignore[reportUnknownVariableType]

from fake_reparo._images import Size
from fake_reparo._payload_schema import RecoveryActionDefinition

_RESERVED_NAMES: Final = ("finished", "alter_variable", "set_continuation", "wait")
_WELL_FORMED_NAME: Final = re.compile(r"[A-Za-z0-9_-]{1,64}")

type Schema = dict[str, object]

_INPUT_SCHEMA_RULES: Final = Draft202012Validator(
    cast(
        Schema,
        json.loads(
            files("fake_reparo").joinpath("input_schema.json").read_text("utf-8")
        ),
    )
)
"""The JSON Schema every `input_schema` must match: a copy of the backend's own file."""


def unusable_definition(definitions: Sequence[RecoveryActionDefinition]) -> str | None:
    """The first definition Reparo can't use and the rule it breaks, or None when all are usable."""
    if not definitions:
        return "The Robot defines no Recovery action, so a Recovery could ask it for nothing"
    seen: set[str] = set()
    for definition in definitions:
        rule = _broken_rule(definition, seen)
        if rule is not None:
            return f"Recovery action definition `{definition.name}`: {rule}"
        seen.add(definition.name)
    return None


def _broken_rule(definition: RecoveryActionDefinition, seen: set[str]) -> str | None:
    if _WELL_FORMED_NAME.fullmatch(definition.name) is None:
        return (
            "the name must be 1 to 64 characters long, "
            "and contain only letters, numbers, and `_`/`-`"
        )
    if definition.name in _RESERVED_NAMES:
        return "the name is one of the backend's own tools"
    if definition.name in seen:
        return "another definition has the same name"
    error = _first_error(_INPUT_SCHEMA_RULES, definition.input_schema)
    return None if error is None else f"input_schema{error}"


def wrong_inputs(
    definition: RecoveryActionDefinition, inputs: object, image_size: Size | None
) -> str | None:
    """How `inputs` break the definition's schema, or None when they match it.

    A Point is `{"x", "y"}` in the pixels of the latest Observation's image, `image_size`; with no
    image, no Point is right.
    """
    schema = cast(Schema, _with_points(definition.input_schema, image_size))
    error = _first_error(Draft202012Validator(schema), inputs)
    return None if error is None else f"action_inputs{error}"


def _with_points(schema: object, image_size: Size | None) -> object:
    """`schema` with each Point spelled out for an image of `image_size`."""
    if isinstance(schema, list):
        return [_with_points(item, image_size) for item in cast(list[object], schema)]
    if not isinstance(schema, dict):
        return schema
    node = cast(Schema, schema)
    if node.get("type") == "object" and node.get("format") == "point":
        width, height = image_size or (0, 0)
        return {
            "type": "object",
            "properties": {
                "x": {"type": "integer", "minimum": 0, "exclusiveMaximum": width},
                "y": {"type": "integer", "minimum": 0, "exclusiveMaximum": height},
            },
            "required": ["x", "y"],
            "additionalProperties": False,
        }
    return {key: _with_points(value, image_size) for key, value in node.items()}


def _first_error(validator: Draft202012Validator, instance: object) -> str | None:
    """`/path: message` of the error that says most, or None when `instance` is valid."""
    errors = validator.iter_errors(cast(Any, instance))  # pyright: ignore[reportAny, reportExplicitAny, reportUnknownMemberType]
    error = cast(ValidationError | None, best_match(errors))
    if error is None:
        return None
    path = "".join(f"/{part}" for part in error.absolute_path)
    return f"{path}: {error.message}"
