"""``nova import`` prints export-supplied text literally, never as Rich markup.

The summary printed verification problems, capsule ids and member failure
details with ``console.print`` unescaped. Those strings carry text from the
export: manifest values and archive member names. A ``[/x]`` in one is a
closing tag with no opening tag, so Rich raised ``MarkupError`` after the
receipt was written: the run ended in a traceback and exit 1 instead of its
documented exit code. Text such as ``[red]run`` was swallowed as styling.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from click.testing import Result
from typer.testing import CliRunner

from import_blob.helpers import (
    crafted_tar,
    export_capsules,
    make_capsule,
    manifest_path,
    read_manifest,
    write_signed_export,
)
from novafabric.cli.main import app
from novafabric.evidence.signing import LocalSigner

runner = CliRunner()


@pytest.fixture(autouse=True)
def _isolated_audit(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Keep CLI-driven audit appends out of the developer's real audit log."""
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "cli-audit.jsonl"))


def _import(source: Path, store_root: Path, public_key: Path) -> Result:
    return runner.invoke(
        app,
        ["import", str(source), "--public-key", str(public_key), "--capsule-dir", str(store_root)],
    )


def test_a_closing_tag_in_a_refused_capsule_id_is_printed_not_parsed(
    source_root: Path,
    tmp_path: Path,
    store_root: Path,
    signer: LocalSigner,
    keys: tuple[Path, Path],
) -> None:
    export_dir = export_capsules(
        [make_capsule(source_root, "run-a", content="A")], tmp_path / "export", signer
    )
    raw = read_manifest(export_dir)
    raw["members"][0]["capsule_id"] = "[/x]"
    manifest_path(export_dir).write_text(json.dumps(raw))

    result = _import(export_dir, store_root, keys[1])

    # The documented refusal exit code, not a MarkupError traceback (exit 1).
    assert result.exit_code == 3, result.output
    assert isinstance(result.exception, SystemExit)
    combined = result.output + result.stderr
    assert "Import refused" in combined
    assert "'[/x]'" in combined


def test_markup_in_a_failed_member_detail_is_printed_literally(
    tmp_path: Path,
    store_root: Path,
    signer: LocalSigner,
    keys: tuple[Path, Path],
) -> None:
    evil = crafted_tar([("capsule.yaml", b"run_id: evil\n"), ("../[/x]", b"d")])
    export_dir = write_signed_export(tmp_path / "hostile", {"evil": evil}, signer)

    result = _import(export_dir, store_root, keys[1])

    assert result.exit_code == 6, result.output
    assert isinstance(result.exception, SystemExit)
    assert "failed:" in result.output
    assert "../[/x]" in result.output
    assert not (store_root / "evil").exists()


def test_a_collision_capsule_id_that_looks_like_a_style_is_shown_as_typed(
    source_root: Path,
    tmp_path: Path,
    store_root: Path,
    signer: LocalSigner,
    keys: tuple[Path, Path],
) -> None:
    # "[red]run" is one safe path segment (no separator), so it is a legal id.
    capsule = make_capsule(source_root, "[red]run", content="A")
    export_dir = export_capsules([capsule], tmp_path / "export", signer)
    first = _import(export_dir, store_root, keys[1])
    assert first.exit_code == 0, first.output

    (store_root / "[red]run" / "outputs" / "stdout.txt").write_text("LOCAL")
    second = _import(export_dir, store_root, keys[1])

    assert second.exit_code == 5, second.output
    assert "collision:" in second.output
    assert "[red]run" in second.output
