"""The SDK ``variant`` block's ``extensions`` reach ``capsule.yaml`` as plain data.

``capsule.yaml`` is written with ``yaml.dump`` and read everywhere with
``yaml.safe_load``. ``extensions`` was copied as given, so a tuple, an
``OrderedDict`` or an enum in it was written as a ``!!python/...`` tag that
``safe_load`` refuses: the whole capsule became unreadable. The manifest
redaction pass also never looked inside a tuple.
"""

from __future__ import annotations

import enum
import math
from collections import OrderedDict

import pytest
import yaml

from novafabric.capture.variant import (
    InvalidVariantAttributionError,
    resolve_variant_attribution,
)

_TRIPLE = {
    "experiment_id": "exp-1",
    "variant_id": "arm-a",
    "assignment_source": "launchdarkly",
}


class _Arm(enum.IntEnum):
    A = 1


class _Name(str, enum.Enum):
    CONTROL = "control"


def _block(extensions: object) -> dict[str, object]:
    resolved = resolve_variant_attribution(
        sdk_values={**_TRIPLE, "extensions": extensions}, environ={}
    )
    assert resolved is not None
    return resolved.to_manifest_block()


def _round_trip(block: dict[str, object]) -> object:
    text = yaml.dump({"variant": block}, allow_unicode=True)
    assert "!!python" not in text, text
    return yaml.safe_load(text)["variant"]


def test_a_tuple_is_recorded_as_a_list_and_reads_back() -> None:
    block = _block({"io.example.cohorts": ("a", "b"), "io.example.n": 3})
    assert block["extensions"] == {"io.example.cohorts": ["a", "b"], "io.example.n": 3}
    assert _round_trip(block) == block


def test_mapping_subclasses_and_enums_become_plain_values() -> None:
    block = _block(
        OrderedDict(
            [
                ("io.example.nested", OrderedDict([("arm", _Arm.A)])),
                ("io.example.name", _Name.CONTROL),
                ("io.example.weight", 0.25),
                ("io.example.flag", True),
                ("io.example.none", None),
            ]
        )
    )
    ext = block["extensions"]
    assert type(ext) is dict
    assert type(ext["io.example.nested"]) is dict
    assert type(ext["io.example.nested"]["arm"]) is int
    assert ext["io.example.nested"]["arm"] == 1
    assert type(ext["io.example.name"]) is str
    assert ext["io.example.name"] == "control"
    assert ext["io.example.flag"] is True
    assert _round_trip(block) == block


@pytest.mark.parametrize(
    "bad",
    [
        object(),
        {"a", "b"},
        b"raw-bytes",
        math.nan,
        math.inf,
        -math.inf,
    ],
    ids=["object", "set", "bytes", "nan", "inf", "-inf"],
)
def test_a_value_that_is_not_json_data_is_refused_before_capture(bad: object) -> None:
    with pytest.raises(InvalidVariantAttributionError, match="extensions"):
        _block({"io.example.k": [bad]})


def test_a_non_string_key_is_refused() -> None:
    with pytest.raises(InvalidVariantAttributionError, match="keys must be strings"):
        _block({"io.example.k": {1: "x"}})


def test_nesting_is_bounded() -> None:
    deep: object = "leaf"
    for _ in range(40):
        deep = [deep]
    with pytest.raises(InvalidVariantAttributionError, match="nested deeper"):
        _block({"io.example.k": deep})


def test_plain_extensions_are_unchanged() -> None:
    ext = {"io.launchdarkly.flag_key": "f", "io.example.list": [1, "two", {"k": None}]}
    assert _block(ext)["extensions"] == ext
