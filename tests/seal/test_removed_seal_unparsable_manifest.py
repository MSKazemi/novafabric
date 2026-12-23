"""A capsule whose ``capsule.yaml`` cannot be parsed: the run list answers, and flags it.

On a host with a seal log, an unsealed capsule's manifest is read to ask the log whether
the run was sealed. One that does not parse used to raise out of the whole list. It must
not read as "never sealed" either, since nothing tells which run it was.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.serve.seal_listing import SealListing

from .test_removed_seal_tampering import (  # noqa: F401 — home is a fixture
    OTHER,
    RUN,
    _seal_into_log,
    home,
)

# PyYAML lets KeyError, IndexError and AttributeError out of its tag constructors.
BROKEN = [
    pytest.param(b"run_id: [", id="syntax"),
    pytest.param(b"a: !!bool x", id="bool-tag"),
    pytest.param(b"a: !!int ''", id="int-tag"),
    pytest.param(b"a: !!timestamp x", id="timestamp-tag"),
    pytest.param(b"\xff\xfe\x00", id="not-text"),
    pytest.param(b"- a", id="not-a-mapping"),
]


def _unsealed(root: Path, name: str, manifest: bytes) -> str:
    capsule = root / name
    capsule.mkdir()
    (capsule / "capsule.yaml").write_bytes(manifest)
    return str(capsule)


@pytest.mark.parametrize("manifest", BROKEN)
def test_the_list_flags_the_broken_capsule_and_still_answers(
    home: Path,  # noqa: F811
    manifest: bytes,
) -> None:
    _seal_into_log(home, OTHER)
    broken = _unsealed(home, "broken", manifest)
    never_sealed = _unsealed(home, "never-sealed", f"run_id: {RUN}\n".encode())
    listing = SealListing()

    rows = listing.flag([{"capsule_path": broken}, {"capsule_path": never_sealed}])

    assert [bool(r.get("seal_invalid")) for r in rows] == [True, False]
    assert listing.invalid_among([broken, never_sealed]) == ([broken], 0)
    assert listing.membership([broken, never_sealed]) == {broken: False}


@pytest.mark.parametrize("manifest", BROKEN)
def test_verify_says_why_instead_of_failing_on_it(
    home: Path,  # noqa: F811
    manifest: bytes,
) -> None:
    _seal_into_log(home, OTHER)
    broken = _unsealed(home, "broken", manifest)

    result = CliRunner().invoke(app, ["verify", broken])

    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit), result.exception
    assert "cannot be parsed" in " ".join(result.output.split())


def test_without_a_log_nothing_is_claimed(
    home: Path,  # noqa: F811
) -> None:
    broken = _unsealed(home, "broken", b"run_id: [")

    assert SealListing().flag([{"capsule_path": broken}]) == [{"capsule_path": broken}]
