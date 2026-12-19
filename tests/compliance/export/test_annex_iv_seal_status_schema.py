"""The annex IV schema's optional ``seal_status``: golden fixtures, valid and invalid.

The property is additive and optional, so the schema keeps its ``$id``, as earlier
additive changes did. An older copy of the schema forbids extra keys and rejects a
document that carries it.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest

jsonschema = pytest.importorskip("jsonschema")

_TESTS = Path(__file__).resolve().parents[2]
_FIXTURES = _TESTS / "fixtures" / "annex-iv"
_SCHEMA = _TESTS.parent / "src" / "novafabric" / "schemas" / "annex-iv-document.schema.json"


def _load(name: str) -> dict[str, Any]:
    document: dict[str, Any] = json.loads((_FIXTURES / name).read_text())
    return document


def _schema() -> dict[str, Any]:
    schema: dict[str, Any] = json.loads(_SCHEMA.read_text())
    return schema


def test_the_healthy_document_has_no_seal_keys_and_is_valid() -> None:
    document = _load("valid-healthy.json")

    assert not {"seal_status", "seal_reason"} & set(document)
    jsonschema.validate(document, _schema())


def test_a_document_over_a_broken_seal_is_valid() -> None:
    document = _load("valid-broken-seal.json")

    assert document["seal_status"] == "digest_mismatch"
    jsonschema.validate(document, _schema())


def test_an_unknown_seal_status_is_invalid() -> None:
    with pytest.raises(jsonschema.ValidationError, match="'fine' is not one of"):
        jsonschema.validate(_load("invalid-unknown-seal-status.json"), _schema())


def test_the_values_are_fixed_and_the_schema_keeps_its_id() -> None:
    schema = _schema()

    assert schema["properties"]["seal_status"]["enum"] == [
        "invalid", "digest_mismatch", "not_covered"
    ]
    assert "seal_status" not in schema["required"]
    assert schema["$id"] == "https://novafabric.dev/schemas/annex-iv-document.schema.json"


def test_an_older_copy_of_the_schema_rejects_the_new_key() -> None:
    older = copy.deepcopy(_schema())
    del older["properties"]["seal_status"], older["properties"]["seal_reason"]

    jsonschema.validate(_load("valid-healthy.json"), older)
    with pytest.raises(jsonschema.ValidationError, match="Additional properties"):
        jsonschema.validate(_load("valid-broken-seal.json"), older)
