"""Markup-shaped values print literally in the sweep-1 CLI modules.

Rich parses the text of ``console.print`` as markup, so a value pasted into it
unescaped could crash the command (``[/x]`` raises ``MarkupError``, a traceback
instead of the message) or change what the reader sees (``[link=...]`` and
``[bold]`` tags vanish into styling). Sweep 1 routes the dynamic values of
annotate, asset, capture_ui, collector, cost_*, erasure, eval_interop, evidence
and export_* through ``novafabric.cli._markup.safe``; these cases pin a few
error and output paths that are easy to reach without a store.

Every case asserts the documented exit code AND that the exit was a clean
``SystemExit`` -- a ``MarkupError`` would also give a non-zero exit code.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app

runner = CliRunner()

CLOSING_TAG = "[/x]"
LINK_TAG = "[link=http://e]x"
# For file-name arguments: pathlib collapses the "//" of LINK_TAG.
PATH_LINK_TAG = "[link=e]x"


def _assert_clean_exit(result: Any, code: int) -> None:
    assert result.exit_code == code, result.output
    assert isinstance(result.exception, SystemExit), repr(result.exception)


@pytest.mark.parametrize("value", [CLOSING_TAG, LINK_TAG])
def test_erasure_request_prints_the_run_id_literally(value: str) -> None:
    result = runner.invoke(app, ["erasure", "request", "--run-id", value])

    _assert_clean_exit(result, 2)
    assert f"run_id={value}" in result.output


def test_erasure_status_prints_the_request_id_literally() -> None:
    result = runner.invoke(app, ["erasure", "status", "--request-id", LINK_TAG])

    _assert_clean_exit(result, 2)
    assert f"request_id={LINK_TAG}" in result.output


@pytest.mark.parametrize("value", [CLOSING_TAG, PATH_LINK_TAG])
def test_cost_attribute_missing_document_prints_the_path_literally(
    value: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)  # a short relative path: no line wrapping
    name = f"{value}.json"

    result = runner.invoke(app, ["cost", "attribute", name])

    _assert_clean_exit(result, 2)
    assert "Document not found:" in result.output
    assert name in result.output


def test_capture_ui_missing_capsule_prints_the_path_literally(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    name = f"{CLOSING_TAG}nope"

    result = runner.invoke(app, ["capture-ui", "show", "--capsule", name])

    _assert_clean_exit(result, 2)
    assert name in result.output


def test_iso42001_invalid_period_keeps_a_style_tag_visible(tmp_path: Path) -> None:
    """``[bold]`` in the period used to be swallowed as styling, hiding the bad input."""
    result = runner.invoke(
        app,
        [
            "export-examiner",
            "iso42001",
            "--output",
            str(tmp_path / "out.zip"),
            "--data-dir",
            str(tmp_path),
            "--period",
            "[bold]x/2026-01-01",
        ],
    )

    _assert_clean_exit(result, 1)
    assert "Invalid period format" in result.output
    assert "[bold]x" in result.output


def test_asset_diff_not_found_message_prints_literally(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from novafabric.cli import asset as asset_cli
    from novafabric.registry.service import AssetNotFoundError

    def _missing(name: str, version: str) -> dict[str, Any]:
        raise AssetNotFoundError(f"Asset not found: {name}@{version}")

    monkeypatch.setattr(asset_cli, "get_asset", _missing)

    result = runner.invoke(app, ["asset", "diff", f"{CLOSING_TAG}@v1", "b@v2"])

    _assert_clean_exit(result, 2)
    assert f"Asset not found: {CLOSING_TAG}@v1" in result.output


def test_asset_diff_prints_spec_values_literally(monkeypatch: pytest.MonkeyPatch) -> None:
    """Diff lines carry spec values verbatim; a tag inside one must not style or crash."""
    from novafabric.cli import asset as asset_cli

    specs = {"v1": {"prompt": f"old {CLOSING_TAG}"}, "v2": {"prompt": f"new {LINK_TAG}"}}

    def _get(name: str, version: str) -> dict[str, Any]:
        return {"version": version, "spec_json": json.dumps(specs[version])}

    monkeypatch.setattr(asset_cli, "get_asset", _get)

    result = runner.invoke(app, ["asset", "diff", "a@v1", "a@v2"])

    _assert_clean_exit(result, 1)  # the specs differ
    assert f"old {CLOSING_TAG}" in result.output
    assert f"new {LINK_TAG}" in result.output
