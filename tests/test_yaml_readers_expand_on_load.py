"""Readers that tests/test_yaml_readers_bounded.py does not reach refuse a file that expands on load.

Each file is a few hundred bytes of anchors and aliases whose expansion is far
over the (lowered) limit. The loader refuses it from the node graph, so nothing
is expanded; every test also has to finish quickly. A control file without the
aliases shows each reader still reads what it was reading.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric import _bounded_yaml
from novafabric.cli.main import app

runner = CliRunner()
REFUSED = "YAML document refused"

#: ~400 bytes on disk; as a tree it holds 10**4 scalars once expanded.
EXPANDING = "x0: &x0 [v, v, v, v, v, v, v, v, v, v]\n" + "".join(
    f"x{n}: &x{n} [{', '.join([f'*x{n - 1}'] * 10)}]\n" for n in range(1, 4)
)
MANIFEST = "run_id: run-a\nstatus: success\ncommand: [python]\n"
SECONDS = 5.0


@pytest.fixture(autouse=True)
def small_limit_and_fast(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr(_bounded_yaml, "MAX_ALIAS_EXPANSION", 500)
    assert len(EXPANDING) < 600
    start = time.monotonic()
    yield
    assert time.monotonic() - start < SECONDS


def _capsule(root: Path, *, expanding: bool, name: str = "run-a") -> Path:
    capsule = root / name
    capsule.mkdir(parents=True)
    (capsule / "capsule.yaml").write_text(MANIFEST + (EXPANDING if expanding else ""))
    return capsule


def _flat(text: str) -> str:
    return " ".join(text.split())


# ── nova classify ────────────────────────────────────────────────────────────


def test_classify_run_input_exits_two(tmp_path: Path) -> None:
    path = tmp_path / "system.yaml"
    path.write_text("name: s\n" + EXPANDING)
    result = runner.invoke(app, ["classify", "run", "--input", str(path)])
    assert result.exit_code == 2, result.output
    assert "not valid YAML" in _flat(result.output)


def test_classify_from_capsule_exits_two(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path, expanding=True)
    result = runner.invoke(app, ["classify", "from-capsule", str(capsule)])
    assert result.exit_code == 2, result.output
    assert "not valid YAML" in _flat(result.output)


def test_classify_vocabulary_listing_shows_no_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.cli import classify

    framework = tmp_path / "vocab" / "fw"
    framework.mkdir(parents=True)
    (framework / "ok.yaml").write_text("version: 1.2.3\nreference: Good\n")
    (framework / "big.yaml").write_text("version: 9.9.9\nreference: Bad\n" + EXPANDING)
    monkeypatch.setattr(classify, "_DEFAULT_VOCAB_DIR", tmp_path / "vocab")
    result = runner.invoke(app, ["classify", "list-vocabularies"])
    assert result.exit_code == 0, result.output
    text = _flat(result.output)
    assert "1.2.3" in text
    assert "9.9.9" not in text


# ── registry suggestions ─────────────────────────────────────────────────────


def test_suggestion_engine_refuses_the_manifest(tmp_path: Path) -> None:
    from novafabric.registry.suggestion_engine import SuggestionEngine

    capsule = _capsule(tmp_path, expanding=True)
    with pytest.raises(_bounded_yaml.YamlLimitError, match=REFUSED):
        SuggestionEngine().analyze(capsule)
    # the control: the same manifest without the aliases is read
    assert SuggestionEngine().analyze(_capsule(tmp_path, expanding=False, name="run-b"))


# ── session view ─────────────────────────────────────────────────────────────


@pytest.mark.parametrize("expanding", [True, False])
def test_session_view_reads_no_status_from_an_expanding_manifest(
    tmp_path: Path, expanding: bool
) -> None:
    from novafabric.session.manifest import MemberRun, capsule_manifest_digest
    from novafabric.session.view import _resolve_one

    capsule = _capsule(tmp_path, expanding=expanding)
    member = MemberRun(
        run_id="run-a",
        capsule_ref=f"run-a@{capsule_manifest_digest(capsule)}",
        sequence=0,
        started_at="2026-07-01T00:00:00Z",
    )
    resolved = _resolve_one(member, tmp_path, None)
    assert resolved.status == "ok"
    assert resolved.run_status == (None if expanding else "success")


# ── export-blob packing ──────────────────────────────────────────────────────


def test_export_blob_names_the_capsule_by_directory_not_by_the_manifest(tmp_path: Path) -> None:
    from novafabric.export_blob.packing import capsule_identifier

    assert capsule_identifier(_capsule(tmp_path, expanding=False, name="dir-a")) == "run-a"
    assert capsule_identifier(_capsule(tmp_path, expanding=True, name="dir-b")) == "dir-b"


# ── assure ───────────────────────────────────────────────────────────────────


def test_assure_reader_refuses_with_the_required_file_error(tmp_path: Path) -> None:
    from novafabric._capsule_fs import CapsuleRequiredFileError
    from novafabric.assure.checks import read_yaml_mapping

    path = _capsule(tmp_path, expanding=True) / "capsule.yaml"
    with pytest.raises(CapsuleRequiredFileError, match=REFUSED) as raised:
        read_yaml_mapping(path)
    assert raised.value.rel == "capsule.yaml"
    control = _capsule(tmp_path, expanding=False, name="run-b") / "capsule.yaml"
    assert read_yaml_mapping(control)["run_id"] == "run-a"


# ── nova cost rollup ─────────────────────────────────────────────────────────


@pytest.mark.parametrize("suffix", [".yaml", ".yml"])
def test_cost_rollup_attribution_file_exits_two(tmp_path: Path, suffix: str) -> None:
    delegation = tmp_path / "delegation.json"
    delegation.write_text('{"grants": []}')
    attribution = tmp_path / f"attribution{suffix}"
    attribution.write_text("facets: {}\n" + EXPANDING)
    result = runner.invoke(app, ["cost", "rollup", str(delegation), str(attribution)])
    assert result.exit_code == 2, result.output
    assert REFUSED in _flat(result.output)


def test_cost_rollup_delegation_file_exits_two(tmp_path: Path) -> None:
    delegation = tmp_path / "delegation.yaml"
    delegation.write_text("grants: []\n" + EXPANDING)
    attribution = tmp_path / "attribution.json"
    attribution.write_text("{}")
    result = runner.invoke(app, ["cost", "rollup", str(delegation), str(attribution)])
    assert result.exit_code == 2, result.output
    assert REFUSED in _flat(result.output)


# ── nova verify (alert run id) ───────────────────────────────────────────────


def test_verify_alert_carries_no_run_id_from_an_expanding_manifest(tmp_path: Path) -> None:
    from novafabric.cli.verify import _manifest_run_id

    assert _manifest_run_id(_capsule(tmp_path, expanding=False)) == "run-a"
    assert _manifest_run_id(_capsule(tmp_path, expanding=True, name="run-b")) is None
