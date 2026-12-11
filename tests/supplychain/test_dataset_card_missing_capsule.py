"""`nova dataset provenance-card --from-capsule <missing dir>` builds and signs nothing.

Bug: the capsule reader treats a missing capsule root like a missing
``lineage.jsonl`` ("no data"), so a mistyped ``--from-capsule`` produced a card
with an empty ``transformHistory`` and, with ``--sign``, signed it: evidence that
the dataset was never transformed, derived from a capsule that does not exist.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app

runner = CliRunner()

FULL = "b17a" + "0" * 60


@pytest.fixture(autouse=True)
def iso_keyring(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    ring = tmp_path / "keyring"
    monkeypatch.setenv("NOVAFABRIC_KEYRING_DIR", str(ring))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    return ring


def _args(from_capsule: Path, out: Path, *extra: str) -> list[str]:
    return [
        "dataset", "provenance-card", "dataset:gaia@2026-05",
        "--source", "oci://reg/gaia:2026-05", "--version", "2026-05",
        "--hash", f"sha256:{FULL}", "--from-capsule", str(from_capsule),
        "--out", str(out), *extra,
    ]


@pytest.mark.parametrize("sign", [False, True])
def test_a_missing_capsule_exits_2_and_writes_nothing(
    tmp_path: Path, iso_keyring: Path, sign: bool
) -> None:
    out = tmp_path / "card.json"
    extra = ("--sign", "--identity", "tester") if sign else ()

    result = runner.invoke(app, _args(tmp_path / "no-such-capsule", out, *extra))

    assert result.exit_code == 2, result.output
    assert isinstance(result.exception, SystemExit), result.exception
    assert "nothing is built or signed" in result.output.replace("\n", " ")
    assert not out.exists()
    assert not any(iso_keyring.glob("*.pem")), "no key is minted for a refused card"


def test_a_file_given_as_the_capsule_is_refused(tmp_path: Path) -> None:
    not_a_dir = tmp_path / "lineage.jsonl"
    not_a_dir.write_text("", encoding="utf-8")
    out = tmp_path / "card.json"

    result = runner.invoke(app, _args(not_a_dir, out))

    assert result.exit_code == 2, result.output
    assert not out.exists()


def test_a_real_capsule_still_yields_its_derivation_edges(tmp_path: Path) -> None:
    capsule = tmp_path / "capsule"
    capsule.mkdir()
    (capsule / "lineage.jsonl").write_text(
        json.dumps({"edge_type": "derived", "edge_id": "e1", "op_type": "filter"}) + "\n",
        encoding="utf-8",
    )
    out = tmp_path / "card.json"

    result = runner.invoke(app, _args(capsule, out))

    assert result.exit_code == 0, result.output
    card = json.loads(out.read_text(encoding="utf-8"))
    history = card["transformHistory"]
    assert len(history) == 1
    assert history[0]["op"] == "derived"
    assert history[0]["producedEdge"] == "e1"


def test_an_existing_capsule_without_lineage_is_still_an_empty_history(tmp_path: Path) -> None:
    capsule = tmp_path / "capsule"
    capsule.mkdir()
    out = tmp_path / "card.json"

    result = runner.invoke(app, _args(capsule, out))

    assert result.exit_code == 0, result.output
    assert json.loads(out.read_text(encoding="utf-8"))["transformHistory"] == []
