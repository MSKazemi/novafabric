"""The fixed list of names has every name NovaFabric writes, and nothing else passes it."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

import novafabric
from novafabric.capture._content_projection import DELIVERY_EXTENSIONS, STRUCTURAL_EXTENSIONS
from novafabric.capture._record_names import (
    KNOWN_EXTENSIONS,
    KNOWN_FIELDS,
    extension_name,
    field_name,
)
from novafabric.capture._tool_content_projection import (
    STRUCTURAL_EXTENSIONS as TOOL_STRUCTURAL_EXTENSIONS,
)

PACKAGE = Path(novafabric.__file__).parent


@pytest.mark.parametrize("schema", ["model-call", "tool-call"])
def test_every_field_of_a_schema_is_known(schema: str) -> None:
    loaded = json.loads((PACKAGE / "schemas" / f"{schema}.schema.json").read_text())
    assert set(loaded["properties"]) - KNOWN_FIELDS == set()


def test_every_extension_that_capture_writes_is_known() -> None:
    literal = re.compile(r"""["']io\.novafabric\.([a-z0-9_.]*[a-z0-9_])["']""")
    written = {
        name
        for part in ("capture", "adapters", "proxy", "mcp", "replay")
        for source in (PACKAGE / part).rglob("*.py")
        for name in literal.findall(source.read_text(encoding="utf-8"))
    }
    assert len(written) > 40
    assert written - KNOWN_EXTENSIONS == set()
    for name in STRUCTURAL_EXTENSIONS | DELIVERY_EXTENSIONS | TOOL_STRUCTURAL_EXTENSIONS:
        assert extension_name(name) == f"extensions.{name}"


@pytest.mark.parametrize("name", ["salary", "Endpoint", "gen_ai.request.salary", "", 7, None])
def test_another_name_is_not_written(name: object) -> None:
    assert field_name(name) == "(other)"
    assert extension_name(name) == "extensions.(other)"
    assert extension_name(f"io.novafabric.{name}") == "extensions.(other)"
