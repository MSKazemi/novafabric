"""No command writes its output over a file a capsule's seal covers.

``--output`` (and the other output options) used to name any path, including a
file the seal covers; the command wrote it and the capsule stopped verifying.
"""

from __future__ import annotations

import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import typer
from typer.testing import CliRunner

from novafabric.capture.orchestrator import CaptureOrchestrator
from novafabric.cli.main import app

from .test_replay_capsule_verifies_when_sealed import (  # noqa: F401 -- fixtures
    _isolated,
    sealing,
)

runner = CliRunner()
COVERED = "model-calls.jsonl"


def _capture(tmp_path: Path, code: str = "print('hi')") -> Path:
    orch = CaptureOrchestrator(base_dir=tmp_path / "runs")
    capsule = orch.run(command=[sys.executable, "-c", code]).capsule_dir
    assert (capsule / ".seal").is_dir()
    return capsule


def _verify(capsule: Path) -> int:
    return runner.invoke(app, ["verify", str(capsule)]).exit_code


def _assert_refused(capsule: Path, name: str, args: list[str]) -> None:
    before = (capsule / name).read_bytes()

    result = runner.invoke(app, args, terminal_width=400)

    said = " ".join(result.output.replace("│", " ").split())
    assert result.exit_code == 2, result.output
    assert "Nothing was written" in said, result.output
    assert (capsule / name).read_bytes() == before
    assert _verify(capsule) == 0


@pytest.mark.usefixtures("sealing")
@pytest.mark.parametrize(
    "command",
    [
        ("export-aibom",),
        ("export-hipaa-proof",),
        ("export-system-card",),
        ("lineage", "export-prov"),
        ("export-rocrate",),
        ("export-ropa",),
        ("evidence", "completeness"),
    ],
    ids=" ".join,
)
def test_an_output_option_never_names_a_sealed_file(
    tmp_path: Path, command: tuple[str, ...]
) -> None:
    capsule = _capture(tmp_path)

    _assert_refused(
        capsule, COVERED, [*command, str(capsule), "--output", str(capsule / COVERED)]
    )

    outside = tmp_path / "out.json"
    result = runner.invoke(app, [*command, str(capsule), "--output", str(outside)])
    assert result.exit_code == 0, result.output
    assert outside.is_file() and _verify(capsule) == 0


@pytest.mark.usefixtures("sealing")
@pytest.mark.parametrize(
    ("command", "name"),
    [
        (("export-aibom",), "aibom.json"),
        (("export-hipaa-proof",), "hipaa-proof.json"),
        (("export-system-card",), "system-card.intoto.json"),
        (("lineage", "export-prov"), "prov.json"),
    ],
    ids=["aibom", "hipaa-proof", "system-card", "prov"],
)
def test_a_default_output_the_seal_covers_is_refused_too(
    tmp_path: Path, command: tuple[str, ...], name: str
) -> None:
    """A workload that wrote the export's default file itself had it sealed."""
    code = (
        "import os; open(os.path.join(os.environ['NOVAFABRIC_CAPSULE_DIR'], "
        f"'{name}'), 'w').write('{{}}')"
    )
    capsule = _capture(tmp_path, code)

    _assert_refused(capsule, name, [*command, str(capsule)])


@pytest.mark.usefixtures("sealing")
def test_a_symlinked_name_for_the_capsule_is_refused(tmp_path: Path) -> None:
    capsule = _capture(tmp_path)
    (tmp_path / "latest").symlink_to(capsule)

    _assert_refused(
        capsule, "capsule.yaml",
        ["export-aibom", str(capsule), "-o", str(tmp_path / "latest" / "capsule.yaml")],
    )


def _leaves(command: Any, path: tuple[str, ...] = ()) -> Iterator[tuple[tuple[str, ...], Any]]:
    children = getattr(command, "commands", None)
    if children is None:
        yield path, command
        return
    for name, child in children.items():
        yield from _leaves(child, (*path, name))


def test_every_command_with_an_output_option_is_guarded() -> None:
    from novafabric.cli._sealed_output import GUARDED, OUTPUT_FLAGS

    unguarded = []
    seen = 0
    for path, command in _leaves(typer.main.get_command(app)):
        if any(
            not getattr(p, "is_flag", False) and OUTPUT_FLAGS.intersection(p.opts)
            for p in command.params
        ):
            seen += 1
            if not getattr(command.callback, GUARDED, False):
                unguarded.append(" ".join(path))
    assert seen > 50 and unguarded == []


@pytest.mark.usefixtures("sealing")
def test_pricing_add_never_rewrites_a_sealed_catalog(tmp_path: Path) -> None:
    """``--catalog`` names a file the command writes, under its own option name."""
    code = (
        "import os; open(os.path.join(os.environ['NOVAFABRIC_CAPSULE_DIR'], "
        "'prices.yaml'), 'w').write('schema_version: \"1\"\\nmodels: []\\n')"
    )
    capsule = _capture(tmp_path, code)

    _assert_refused(
        capsule, "prices.yaml",
        ["pricing", "add", "m", "--input", "1", "--catalog",
         str(capsule / "prices.yaml")],
    )
