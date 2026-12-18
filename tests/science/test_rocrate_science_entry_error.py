# Copyright 2024 NovaFabric Contributors
# Apache-2.0 License
"""``nova export-rocrate-science``: a capsule entry the carrier refuses exits 1, no traceback.

The carrier (``nova export-rocrate``) raises :class:`CapsuleEntryError` for a symlink in
the capsule; the science command caught only ScienceProvenanceError/ValidationError, so
that refusal escaped as a traceback.
"""

from __future__ import annotations

import os
import shutil
from collections.abc import Callable
from pathlib import Path

from typer.testing import CliRunner

from novafabric.cli.main import app

from .conftest import FULL_RECEIPT, RUN_ID

runner = CliRunner()


def _flat(text: str) -> str:
    return "".join(text.split())


def test_a_symlink_in_the_capsule_exits_1_with_a_message(
    capsule_factory: Callable[..., Path], tmp_path: Path
) -> None:
    capsule = capsule_factory(receipt_kwargs=FULL_RECEIPT)
    shutil.rmtree(capsule / ".seal")  # not about the seal; an edited one refuses
    target = tmp_path / "outside.txt"
    target.write_text("secret")
    os.symlink(target, capsule / "notes.txt")
    out_dir = tmp_path / "crates"

    result = runner.invoke(
        app, ["export-rocrate-science", "--capsule", str(capsule), "--out", str(out_dir)]
    )

    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit)
    assert "notes.txt" in _flat(result.output)
    assert not (out_dir / f"{RUN_ID}.science.rocrate.zip").exists()


def test_a_markup_like_entry_name_is_printed_literally(
    capsule_factory: Callable[..., Path], tmp_path: Path
) -> None:
    capsule = capsule_factory(receipt_kwargs=FULL_RECEIPT)
    shutil.rmtree(capsule / ".seal")  # not about the seal; an edited one refuses
    target = tmp_path / "outside.txt"
    target.write_text("x")
    os.symlink(target, capsule / "[bold]link")

    result = runner.invoke(app, ["export-rocrate-science", "--capsule", str(capsule)])

    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit)
    assert "[bold]link" in _flat(result.output)  # escaped, not consumed as markup


def test_a_clean_capsule_still_exports(
    capsule_factory: Callable[..., Path], tmp_path: Path
) -> None:
    capsule = capsule_factory(receipt_kwargs=FULL_RECEIPT)
    out_dir = tmp_path / "crates"
    result = runner.invoke(
        app, ["export-rocrate-science", "--capsule", str(capsule), "--out", str(out_dir)]
    )
    assert result.exit_code == 0, result.output
    assert (out_dir / f"{RUN_ID}.science.rocrate.zip").is_file()
