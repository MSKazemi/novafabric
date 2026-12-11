"""A capsule.yaml that is not a UTF-8 YAML mapping is skipped, not a 500 for every run.

``yaml.safe_load`` returns a list for ``- a`` and an int for ``42``; the run list
then raised ``AttributeError`` on ``m.get``. Non-UTF-8 bytes raised
``UnicodeDecodeError``. Neither is a ``yaml.YAMLError``, which is what every caller
skips, so one such capsule took the whole list down.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from novafabric.serve.capsule_loader import (
    ManifestFormatError,
    list_run_summaries,
    load_capsule_manifest,
    run_summaries_for,
)

_GOOD = "run_id: good-run\nstatus: success\ncreated_at: '2026-12-11T00:00:00+00:00'\n"


def _capsule(base: Path, name: str, manifest: bytes) -> Path:
    d = base / name
    d.mkdir(parents=True)
    (d / "capsule.yaml").write_bytes(manifest)
    return d


_BAD_MANIFESTS = [
    pytest.param(b"- a\n- b\n", id="list"),
    pytest.param(b"42\n", id="int"),
    pytest.param(b"just a string\n", id="str"),
    pytest.param(b"'' \n", id="empty-str"),
    pytest.param(b"run_id: \xff\xfe bad\n", id="not-utf8"),
]


@pytest.mark.parametrize("raw", _BAD_MANIFESTS)
def test_a_non_mapping_or_non_utf8_manifest_raises_the_named_error(tmp_path, raw) -> None:
    d = _capsule(tmp_path, "bad", raw)
    with pytest.raises(ManifestFormatError):
        load_capsule_manifest(d)


def test_the_error_is_what_existing_callers_already_catch(tmp_path) -> None:
    d = _capsule(tmp_path, "bad", b"- a\n")
    with pytest.raises(yaml.YAMLError):
        load_capsule_manifest(d)
    with pytest.raises(ValueError):
        load_capsule_manifest(d)


def test_the_message_names_the_shape_not_the_content(tmp_path) -> None:
    d = _capsule(tmp_path, "bad", b"- secret-looking-value\n")
    with pytest.raises(ManifestFormatError) as info:
        load_capsule_manifest(d)
    assert "list, not a mapping" in str(info.value)
    assert "secret-looking-value" not in str(info.value)


def test_deep_nesting_is_a_format_error_not_a_recursion_error(tmp_path) -> None:
    d = _capsule(tmp_path, "deep", b"[" * 100_000 + b"]" * 100_000)
    with pytest.raises(yaml.YAMLError):
        load_capsule_manifest(d)


def test_an_empty_manifest_is_still_an_empty_mapping(tmp_path) -> None:
    d = _capsule(tmp_path, "empty", b"")
    assert load_capsule_manifest(d) == {}


def test_a_mapping_still_loads(tmp_path) -> None:
    d = _capsule(tmp_path, "good", _GOOD.encode())
    assert load_capsule_manifest(d)["run_id"] == "good-run"


@pytest.mark.parametrize("raw", _BAD_MANIFESTS)
def test_the_run_list_skips_the_bad_capsule_and_keeps_the_rest(tmp_path, raw) -> None:
    _capsule(tmp_path, "good", _GOOD.encode())
    _capsule(tmp_path, "bad", raw)

    rows = list_run_summaries(tmp_path)

    assert [r["run_id"] for r in rows] == ["good-run"]


def test_run_summaries_for_skips_it_too(tmp_path) -> None:
    _capsule(tmp_path, "good", _GOOD.encode())
    _capsule(tmp_path, "bad", b"42\n")

    assert [r["run_id"] for r in run_summaries_for(tmp_path, ["good-run", "bad"])] == [
        "good-run"
    ]
