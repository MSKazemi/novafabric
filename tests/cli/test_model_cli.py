"""``nova model chain show|verify`` CLI smoke (ADR-0152 NF-202, experimental)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import yaml
from _help_assert import assert_flag_in_help
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.provenance.chain_report import BOUNDARY_LINE
from novafabric.provenance.model_provenance import (
    CheckpointHop,
    ModelProvenanceFacet,
    chain_head,
)

runner = CliRunner()

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "model-chain"
A, B, C = ("sha256:" + ch * 64 for ch in "abc")


def _flat(text: str) -> str:
    return " ".join(text.split())


def _write_capsule(root: Path, manifest: Any) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "capsule.yaml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    return root


def _intact_capsule(tmp_path: Path) -> Path:
    hops = [
        CheckpointHop(stage="base", checkpoint_id="base-8b", checkpoint_digest=A),
        CheckpointHop(stage="sft", checkpoint_id="sft-v3", checkpoint_digest=B, parent=A),
        CheckpointHop(stage="rlhf", checkpoint_id="rlhf-v3", checkpoint_digest=C, parent=B),
    ]
    facet = ModelProvenanceFacet(
        model_id="example-org/chat-8b",
        checkpoint_chain=hops,
        checkpoint_chain_head=chain_head(hops),
    )
    block = facet.model_dump(mode="json", exclude_none=True)
    return _write_capsule(tmp_path / "intact", {"facets": {"model_provenance": block}})


def _verify(capsule: Path, *extra: str):  # type: ignore[no-untyped-def]
    return runner.invoke(app, ["model", "chain", "verify", "--capsule", str(capsule), *extra])


def _show(capsule: Path, *extra: str):  # type: ignore[no-untyped-def]
    return runner.invoke(app, ["model", "chain", "show", "--capsule", str(capsule), *extra])


def _clean_exit(result: Any) -> bool:
    return result.exception is None or isinstance(result.exception, SystemExit)


# ---------------------------------------------------------------------- verify


def test_intact_chain_exits_0(tmp_path: Path) -> None:
    result = _verify(_intact_capsule(tmp_path))
    assert result.exit_code == 0, result.output
    out = _flat(result.output)
    assert "Chain: intact (3 hops)" in out
    assert "Head: matches the recorded checkpoint_chain_head" in out
    assert "Not checked: hop attestation signatures" in out
    assert _flat(BOUNDARY_LINE) in out


def test_valid_fixture_without_a_head_exits_3() -> None:
    result = _verify(FIXTURES / "valid")
    assert result.exit_code == 3, result.output
    assert "Chain: unbound (3 hops)" in result.output
    assert "truncation is not detectable" in result.output
    assert "Fingerprint: pinned" in result.output


def test_broken_parent_exits_4_naming_the_hop() -> None:
    result = _verify(FIXTURES / "broken-parent")
    assert result.exit_code == 4, result.output
    assert "broken_parent:" in result.output
    assert "'rlhf-v3'" in result.output
    assert _flat(BOUNDARY_LINE) in _flat(result.output)


def test_head_mismatch_exits_4() -> None:
    result = _verify(FIXTURES / "head-mismatch")
    assert result.exit_code == 4, result.output
    assert "head_mismatch:" in result.output
    assert "does not match the recorded checkpoint_chain_head" in result.output


def test_broken_parent_json() -> None:
    result = _verify(FIXTURES / "broken-parent", "--json")
    assert result.exit_code == 4
    payload = json.loads(result.output)
    assert payload["status"] == "broken"
    assert [f["code"] for f in payload["findings"]] == ["broken_parent"]
    assert payload["findings"][0]["checkpoint_id"] == "rlhf-v3"
    assert payload["flags"]["no_broken_parent"] is False
    assert payload["boundary_line"] == BOUNDARY_LINE


def test_capsule_without_the_facet_exits_3(tmp_path: Path) -> None:
    capsule = _write_capsule(tmp_path / "plain", {"run_id": "01J8AY7M7QM4YZ2K7N9DPBYM09"})
    result = _verify(capsule, "--json")
    assert result.exit_code == 3
    assert json.loads(result.output)["status"] == "absent"


def test_malformed_facet_exits_2() -> None:
    result = _verify(FIXTURES / "malformed")
    assert result.exit_code == 2
    assert "facets.model_provenance is malformed" in result.output
    assert _clean_exit(result)


def test_binary_fingerprint_exits_2_not_a_traceback(tmp_path: Path) -> None:
    root = tmp_path / "binary"
    root.mkdir()
    (root / "capsule.yaml").write_text(
        "facets:\n"
        "  model_provenance:\n"
        "    model_id: m\n"
        "    weight_fingerprint:\n"
        "      fingerprint_scheme: model_signing_manifest\n"
        "      fingerprint_digest: !!binary aGVsbG8=\n",
        encoding="utf-8",
    )
    result = _verify(root)
    assert result.exit_code == 2, result.output
    assert _clean_exit(result)


def test_manifest_that_is_not_a_mapping_exits_2(tmp_path: Path) -> None:
    capsule = _write_capsule(tmp_path / "list", ["not", "a", "mapping"])
    result = _verify(capsule)
    assert result.exit_code == 2
    assert "not a mapping" in result.output


def test_unparsable_manifest_exits_2(tmp_path: Path) -> None:
    root = tmp_path / "bad-yaml"
    root.mkdir()
    (root / "capsule.yaml").write_text("facets: [unclosed\n", encoding="utf-8")
    result = _verify(root)
    assert result.exit_code == 2
    assert "could not parse capsule.yaml" in result.output


def test_symlinked_manifest_is_refused(tmp_path: Path) -> None:
    real = _intact_capsule(tmp_path)
    linked = tmp_path / "linked"
    linked.mkdir()
    (linked / "capsule.yaml").symlink_to(real / "capsule.yaml")
    result = _verify(linked)
    assert result.exit_code == 2
    assert "symbolic link" in result.output


def test_missing_capsule_exits_2(tmp_path: Path) -> None:
    result = _verify(tmp_path / "nowhere" / "capsule")
    assert result.exit_code == 2
    assert _clean_exit(result)


def test_control_characters_in_model_id_are_escaped(tmp_path: Path) -> None:
    facet = {"model_id": "evil\x1b[2Jmodel", "checkpoint_chain": [
        {"stage": "base", "checkpoint_id": "base\x1b]0;x\x07", "checkpoint_digest": A}
    ]}
    capsule = _write_capsule(tmp_path / "ctrl", {"facets": {"model_provenance": facet}})
    for result in (_verify(capsule), _show(capsule)):
        assert "\x1b" not in result.output
        assert "\x07" not in result.output
    assert "evil\\u001b[2Jmodel" in _verify(capsule).output


# ------------------------------------------------------------------------ show


def test_show_lists_hops_in_stored_order() -> None:
    result = _show(FIXTURES / "valid")
    assert result.exit_code == 0, result.output
    out = result.output
    assert out.index("base-8b") < out.index("sft-v3") < out.index("rlhf-v3")
    assert "parents: none (root)" in out
    assert _flat(BOUNDARY_LINE) in _flat(out)


def test_show_of_a_broken_chain_still_exits_0() -> None:
    result = _show(FIXTURES / "broken-parent")
    assert result.exit_code == 0
    assert "Chain: broken (3 hops)" in result.output


def test_show_json(tmp_path: Path) -> None:
    result = _show(_intact_capsule(tmp_path), "--json")
    assert result.exit_code == 0
    payload = json.loads(result.output)
    assert [h["checkpoint_id"] for h in payload["chain"]] == ["base-8b", "sft-v3", "rlhf-v3"]
    assert payload["chain"][1]["parents"] == [A]


def test_show_without_a_chain(tmp_path: Path) -> None:
    capsule = _write_capsule(tmp_path / "plain", {"run_id": "x"})
    result = _show(capsule)
    assert result.exit_code == 0
    assert "no checkpoint chain recorded" in result.output


def test_help_renders() -> None:
    for sub in ("show", "verify"):
        result = runner.invoke(app, ["model", "chain", sub, "--help"])
        assert result.exit_code == 0
        assert_flag_in_help(result, "--capsule")
