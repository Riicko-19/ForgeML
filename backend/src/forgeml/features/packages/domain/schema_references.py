"""Whether the references inside a model's schema can be followed.

`check_schema` only confirms that a `$ref` is a string. A misspelt target passes
it and then fails every prediction, so the targets are looked up here, while the
package can still be rejected. The lookup is the one the validator itself uses.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from graphlib import CycleError, TopologicalSorter
from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from referencing.exceptions import Unresolvable
from referencing.jsonschema import DRAFT202012, EMPTY_REGISTRY

REFERENCE_KEYWORDS = ("$ref", "$dynamicRef")

#: Keywords that apply another schema to the *same* value. A loop made only of
#: these never reaches a smaller value, so checking against it never ends.
_SAME_VALUE = ("not", "if", "then", "else")
_SAME_VALUE_LISTS = ("allOf", "anyOf", "oneOf")


def references_in(schema: Mapping[str, Any]) -> Iterator[str]:
    """The references one schema object makes directly."""

    for keyword in REFERENCE_KEYWORDS:
        reference = schema.get(keyword)
        if isinstance(reference, str):
            yield reference


def find_reference_problem(document: Mapping[str, Any]) -> str | None:
    """Why a reference in this schema cannot be followed, or None if all can.

    Expects a document that already passed `check_schema` and the size limits.
    """

    root = EMPTY_REGISTRY.resolver_with_root(DRAFT202012.create_resource(document))
    pending: list[tuple[Any, Any]] = [(document, root)]
    applies: dict[int, set[int]] = {}
    while pending:
        schema, resolver = pending.pop()
        if not isinstance(schema, Mapping) or id(schema) in applies:
            continue
        applies[id(schema)] = {id(part) for part in _same_value_parts(schema)}
        for reference in references_in(schema):
            try:
                found = resolver.lookup(reference)
                Draft202012Validator.check_schema(found.contents)
            except (Unresolvable, SchemaError, LookupError, TypeError, ValueError):
                return "schema has a reference to a definition that does not exist"
            applies[id(schema)].add(id(found.contents))
            pending.append((found.contents, found.resolver))
        for part in DRAFT202012.subresources_of(schema):
            resource = DRAFT202012.create_resource(part)
            pending.append((part, resolver.in_subresource(resource)))
    try:
        TopologicalSorter(applies).prepare()
    except CycleError:
        return "schema has references that only lead back to themselves"
    return None


def _same_value_parts(schema: Mapping[str, Any]) -> Iterator[Any]:
    parts = [schema[keyword] for keyword in _SAME_VALUE if keyword in schema]
    for keyword in _SAME_VALUE_LISTS:
        parts.extend(schema.get(keyword, ()))
    parts.extend(schema.get("dependentSchemas", {}).values())
    # `true` and `false` are shared objects, so they would look like one node.
    return (part for part in parts if isinstance(part, Mapping))
