"""``nova lineage emit-openlineage`` and ``nova energy attest`` put out statements about a run, so
they refuse a capsule whose seal was removed or does not verify, as every export does."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest
from typer.testing import Result

from .test_unusable_seal_config import (  # noqa: F401 — host is a fixture
    Host,
    _misspell,
    _never_sealed,
    _nova,
    host,
)

Run = Callable[[Path, Path], Result]

COMMANDS: dict[str, Run] = {
    "emit-openlineage": lambda capsule, out: _nova(
        "lineage", "emit-openlineage", str(capsule), "--output", str(out)
    ),
    "energy attest": lambda capsule, out: _nova(
        "energy", "attest", str(capsule), "--rapl-base", str(out.parent / "none"), "-o", str(out)
    ),
}


@pytest.fixture(params=COMMANDS)
def run(request: pytest.FixtureRequest) -> Run:
    return COMMANDS[request.param]


def _refused(done: Result, out: Path, reason: str) -> None:
    assert done.exit_code == 2, done.output
    assert reason in done.stderr
    assert not out.exists()


def test_a_sound_or_never_sealed_capsule_is_taken(
    host: Host, run: Run, tmp_path: Path  # noqa: F811
) -> None:
    for capsule in (host.signed, _never_sealed(host)):
        done = run(capsule, tmp_path / f"{capsule.name}.jsonl")
        assert done.exit_code == 0, done.output
        assert (tmp_path / f"{capsule.name}.jsonl").exists()


def test_a_removed_seal_is_refused(host: Host, run: Run, tmp_path: Path) -> None:  # noqa: F811
    _refused(run(host.stripped, tmp_path / "o"), tmp_path / "o", "seal_removed")


def test_an_edited_capsule_is_refused(host: Host, run: Run, tmp_path: Path) -> None:  # noqa: F811
    with (host.signed / "capsule.yaml").open("a") as manifest:
        manifest.write("edited: true\n")
    _refused(run(host.signed, tmp_path / "o"), tmp_path / "o", "evidence_modified")


def test_an_unusable_config_is_refused(host: Host, run: Run, tmp_path: Path) -> None:  # noqa: F811
    never = _never_sealed(host)
    _misspell(host)
    _refused(run(never, tmp_path / "o"), tmp_path / "o", "seal_config_unusable")


def test_a_signed_manifest_that_cannot_be_read_is_refused(
    host: Host, run: Run, tmp_path: Path  # noqa: F811
) -> None:
    (host.signed / ".seal" / "manifest.dsse").write_text("not an envelope")
    done = run(host.signed, tmp_path / "o")
    assert done.exit_code == (1 if run is COMMANDS["emit-openlineage"] else 2), done.output
    assert "nova verify" in done.stderr
    assert not (tmp_path / "o").exists()


def test_a_refusal_is_said_once(host: Host, run: Run, tmp_path: Path) -> None:  # noqa: F811
    done = run(host.stripped, tmp_path / "o")
    assert "Finding:" not in done.stderr and done.stderr.count("seal_removed") == 1


def test_energy_attest_leaves_the_capsule_as_it_was(host: Host) -> None:  # noqa: F811
    done = _nova("energy", "attest", str(host.stripped))
    assert done.exit_code == 2 and "seal_removed" in done.stderr
    assert not (host.stripped / "energy-receipts.jsonl").exists()


def test_a_folder_with_one_removed_seal_emits_nothing(
    host: Host, tmp_path: Path  # noqa: F811
) -> None:
    """Every capsule is checked before the first is sent, as for a damaged one."""
    out = tmp_path / "events.ndjson"
    _never_sealed(host)
    done = COMMANDS["emit-openlineage"](host.stripped.parent, out)
    _refused(done, out, "seal_removed")
    assert host.stripped.name in done.stderr and "delivered" not in done.output
