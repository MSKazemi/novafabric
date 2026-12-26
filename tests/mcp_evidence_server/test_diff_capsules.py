"""``diff_capsules``: a structural comparison of two capsules' manifests (issue #244).

The tool compares what two manifests *claim*: the summary allowlist and the evidence
file digests. It opens no evidence file, returns no digest value and none of the content
the other tools withhold, and says that the claims are unverified.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import pytest
import yaml

from novafabric.mcp import evidence_tools
from novafabric.mcp.evidence_tools import SUMMARY_FIELDS, EvidenceScope, EvidenceToolError

from .conftest import PROMPT, SECRET, write_capsule


def entry(hex_char: str) -> dict[str, object]:
    """One ADR-0251 ``evidence_digests`` entry, the shape capture writes."""
    return {"sha256": "sha256:" + hex_char * 64, "size_bytes": 3}


def test_fields_are_split_into_same_different_and_one_sided(runs: Path) -> None:
    write_capsule(runs, "a", status="success", exit_code=0, alias="nightly")
    write_capsule(runs, "b", status="failure", exit_code=1, session_id="s-1")
    diff = EvidenceScope.from_paths([runs]).diff_capsules("a", "b")
    fields = diff["fields"]
    assert fields["different"]["status"] == {
        "a": "success",
        "b": "failure",
        "display_identical": False,
    }
    assert fields["different"]["exit_code"] == {"a": 0, "b": 1, "display_identical": False}
    assert fields["different"]["run_id"] == {"a": "a", "b": "b", "display_identical": False}
    assert fields["only_a"] == {"alias": "nightly"}
    assert fields["only_b"] == {"session_id": "s-1"}
    assert {"created_at", "model_call_count"} <= set(fields["same"])
    compared = set(fields["same"]) | set(fields["different"])
    compared |= set(fields["only_a"]) | set(fields["only_b"])
    assert compared <= set(SUMMARY_FIELDS)
    assert diff["a"] == {
        "root": 0,
        "capsule": "a",
        "manifest_source": "capsule.yaml",
        "sealed": False,
        "capture_incomplete": False,
        "capture_tampered": False,
    }
    assert diff["b"]["capsule"] == "b"
    assert diff["signature_checked"] is False
    assert "verify_capsule" in diff["basis"]


def test_a_capsule_compared_with_itself_has_no_difference(
    runs: Path, sealed: Callable[[Path, str], Path]
) -> None:
    sealed(runs, "a")
    diff = EvidenceScope.from_paths([runs]).diff_capsules("a", "a")
    assert diff["fields"]["different"] == {}
    assert diff["fields"]["only_a"] == {} and diff["fields"]["only_b"] == {}
    assert diff["fields"]["not_compared"] == []
    assert "run_id" in diff["fields"]["same"]
    files = diff["evidence_files"]
    assert files["recorded"] == {"a": "present", "b": "present"}
    assert files["same_count"] == 1  # model-calls.jsonl, digested by the seal fixture
    assert files["only_a"]["names"] == [] and files["only_b"]["names"] == []
    assert files["digest_differs"]["names"] == []


def test_evidence_files_are_compared_by_digest_and_no_digest_is_returned(
    runs: Path, sealed: Callable[[Path, str], Path]
) -> None:
    sealed(runs, "a")
    b = runs / "b"
    b.mkdir()
    (b / "model-calls.jsonl").write_text('{"model": "other"}\n')
    (b / "tool-calls.jsonl").write_text("{}\n")
    digests_a = yaml.safe_load((runs / "a" / "capsule.yaml").read_text())["evidence_digests"]
    digests_b = {
        "model-calls.jsonl": entry("1"),
        "tool-calls.jsonl": entry("2"),
    }
    (b / "capsule.yaml").write_text(yaml.safe_dump({"run_id": "b", "evidence_digests": digests_b}))
    diff = EvidenceScope.from_paths([runs]).diff_capsules("a", "b")
    files = diff["evidence_files"]
    assert files["digest_differs"] == {
        "names": ["model-calls.jsonl"],
        "count": 1,
        "truncated": False,
    }
    assert files["only_b"] == {"names": ["tool-calls.jsonl"], "count": 1, "truncated": False}
    assert files["only_a"] == {"names": [], "count": 0, "truncated": False}
    assert files["same_count"] == 0
    assert files["recorded"] == {"a": "present", "b": "present"}
    text = json.dumps(diff)
    hexes = [d["sha256"].split(":")[-1] for d in [*digests_a.values(), *digests_b.values()]]
    assert len(hexes) == 3 and all(len(h) == 64 for h in hexes)
    for hex_digest in hexes:
        assert hex_digest not in text


def test_a_side_without_evidence_digests_is_reported_not_guessed(runs: Path) -> None:
    write_capsule(runs, "a")
    write_capsule(runs, "b", evidence_digests={"model-calls.jsonl": entry("3")})
    files = EvidenceScope.from_paths([runs]).diff_capsules("a", "b")["evidence_files"]
    assert files["recorded"] == {"a": "absent", "b": "present"}
    assert files["only_b"]["names"] == []  # no claim on side a: nothing is "added"
    assert files["digest_differs"]["names"] == []


def test_a_sealed_side_is_compared_by_its_signed_payload(
    runs: Path, sealed: Callable[[Path, str], Path]
) -> None:
    capsule = sealed(runs, "a")
    data = yaml.safe_load((capsule / "capsule.yaml").read_text())
    data["status"] = "forged"
    (capsule / "capsule.yaml").write_text(yaml.safe_dump(data))
    write_capsule(runs, "b")
    diff = EvidenceScope.from_paths([runs]).diff_capsules("a", "b")
    assert diff["a"]["sealed"] is True
    assert diff["a"]["manifest_source"] == ".seal/manifest.dsse"
    assert "status" in diff["fields"]["same"]  # the signed "success", not the edit


def test_nothing_withheld_by_the_summary_appears_and_secrets_are_masked(
    tmp_path: Path, runs: Path
) -> None:
    write_capsule(runs, "a", alias=SECRET, metadata={"note": PROMPT})
    write_capsule(runs, "b", host="other-host", error=PROMPT)
    diff = EvidenceScope.from_paths([runs]).diff_capsules("a", "b")
    text = json.dumps(diff)
    for leaked in (PROMPT, SECRET, "build-host-7", "other-host", str(tmp_path), "agent.py"):
        assert leaked not in text
    assert "[REDACTED:" in diff["fields"]["only_a"]["alias"]
    for key in ("command", "host", "working_directory", "metadata", "error"):
        assert key not in text


def test_long_name_lists_are_capped_and_marked(runs: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(evidence_tools, "MAX_ITEMS", 3)
    write_capsule(runs, "a", evidence_digests={})
    names = {f"f{i:02d}.jsonl": entry("4") for i in range(5)}
    write_capsule(runs, "b", evidence_digests=names)
    only_b = EvidenceScope.from_paths([runs]).diff_capsules("a", "b")["evidence_files"]["only_b"]
    assert only_b == {
        "names": ["f00.jsonl", "f01.jsonl", "f02.jsonl"],
        "count": 5,
        "truncated": True,
    }


def test_scope_indexes_choose_between_same_named_capsules(tmp_path: Path) -> None:
    first, second = tmp_path / "one", tmp_path / "two"
    write_capsule(first, "r", status="success")
    write_capsule(second, "r", status="failure")
    scope = EvidenceScope.from_paths([first, second])
    with pytest.raises(EvidenceToolError) as info:
        scope.diff_capsules("r", "r")
    assert info.value.code == "ambiguous_capsule"
    diff = scope.diff_capsules("r", "r", root_a=0, root_b=1)
    assert diff["a"]["root"] == 0 and diff["b"]["root"] == 1
    assert diff["fields"]["different"]["status"] == {
        "a": "success",
        "b": "failure",
        "display_identical": False,
    }


@pytest.mark.parametrize(
    ("capsule_a", "capsule_b", "code"),
    [
        ("a", None, "invalid_argument"),
        (None, "a", "invalid_argument"),
        ("a", "../a", "invalid_argument"),
        ("a", "missing", "capsule_not_found"),
        ("missing", "a", "capsule_not_found"),
        ("a", "bad", "capsule_unreadable"),
    ],
)
def test_either_side_fails_with_the_summary_tools_codes(
    runs: Path, capsule_a: object, capsule_b: object, code: str
) -> None:
    write_capsule(runs, "a")
    bad = runs / "bad"
    bad.mkdir()
    (bad / "capsule.yaml").write_text("- not\n- a mapping\n")
    with pytest.raises(EvidenceToolError) as info:
        EvidenceScope.from_paths([runs]).diff_capsules(capsule_a, capsule_b)
    assert info.value.code == code


def test_the_tool_writes_nothing(runs: Path, sealed: Callable[[Path, str], Path]) -> None:
    from .conftest import snapshot

    sealed(runs, "a")
    write_capsule(runs, "b")
    before = snapshot(runs)
    EvidenceScope.from_paths([runs]).diff_capsules("a", "b")
    assert snapshot(runs) == before


@pytest.mark.parametrize(
    "digests",
    [
        ["model-calls.jsonl"],
        {"model-calls.jsonl": {"nested": "x"}},
        {1: entry("5")},
        {"model-calls.jsonl": "sha256:" + "7" * 64},
    ],
    ids=["a-list", "an-entry-without-sha256", "a-non-string-name", "a-bare-string-entry"],
)
def test_an_unusable_digest_map_is_named_and_never_compared(runs: Path, digests: object) -> None:
    write_capsule(runs, "a", evidence_digests=digests)
    write_capsule(runs, "b", evidence_digests={"model-calls.jsonl": entry("6")})
    files = EvidenceScope.from_paths([runs]).diff_capsules("a", "b")["evidence_files"]
    assert files["recorded"] == {"a": "unusable", "b": "present"}
    assert files["only_b"]["names"] == [] and files["digest_differs"]["names"] == []


def test_values_are_compared_by_type_not_by_their_text(runs: Path) -> None:
    capsule = runs / "a"
    capsule.mkdir()
    (capsule / "capsule.yaml").write_text(
        "run_id: r\nduration_ms: .inf\ncreated_at: 2026-11-27 01:02:03\n"
    )
    write_capsule(runs, "b", run_id="r", duration_ms="inf", created_at="2026-11-27T01:02:03")
    fields = EvidenceScope.from_paths([runs]).diff_capsules("a", "b")["fields"]
    assert fields["different"]["duration_ms"] == {"a": "inf", "b": "inf", "display_identical": True}
    assert "created_at" in fields["different"]
    assert "run_id" in fields["same"]


def test_a_difference_past_the_display_cut_is_still_reported(runs: Path) -> None:
    head = "x" * (evidence_tools.MAX_STRING_CHARS + 10)
    # Neither is id-shaped at this length, so both show the same "withheld" marker.
    write_capsule(runs, "a", session_id=head + "A")
    write_capsule(runs, "b", session_id=head + "B")
    shown = EvidenceScope.from_paths([runs]).diff_capsules("a", "b")["fields"]["different"]
    assert shown["session_id"]["a"] == shown["session_id"]["b"]
    assert shown["session_id"]["display_identical"] is True
    write_capsule(runs, "c", status="success")
    write_capsule(runs, "d", status="failure")
    other = EvidenceScope.from_paths([runs]).diff_capsules("c", "d")["fields"]["different"]
    assert other["status"]["display_identical"] is False


def test_mapping_order_and_non_string_keys_do_not_break_the_comparison(runs: Path) -> None:
    for name, text in (
        ("a", "run_id: r\nusage_totals: {1: a, b: c}\n"),
        ("b", "run_id: r\nusage_totals: {b: c, 1: a}\n"),
        ("c", "run_id: r\nusage_totals: {'1': a, b: c}\n"),
    ):
        (runs / name).mkdir()
        (runs / name / "capsule.yaml").write_text(text)
    scope = EvidenceScope.from_paths([runs])
    assert "usage_totals" in scope.diff_capsules("a", "b")["fields"]["same"]
    assert "usage_totals" in scope.diff_capsules("a", "c")["fields"]["different"]


def test_a_self_referencing_alias_makes_the_capsule_unreadable(runs: Path) -> None:
    for name in ("a", "b"):
        (runs / name).mkdir()
        (runs / name / "capsule.yaml").write_text("run_id: r\nusage_totals: &x [*x]\n")
    with pytest.raises(EvidenceToolError) as info:
        EvidenceScope.from_paths([runs]).diff_capsules("a", "b")
    assert info.value.code == "capsule_unreadable"
    assert "YAML document refused" in info.value.message


@pytest.mark.parametrize("capsule_b", ["missing", "r"])
def test_a_refusal_names_the_side_it_came_from(tmp_path: Path, capsule_b: str) -> None:
    first, second = tmp_path / "one", tmp_path / "two"
    write_capsule(first, "r")
    write_capsule(second, "r")
    with pytest.raises(EvidenceToolError) as info:
        EvidenceScope.from_paths([first, second]).diff_capsules("r", capsule_b, root_a=0)
    assert info.value.message.startswith("capsule_b: ")
    if capsule_b == "r":
        assert info.value.code == "ambiguous_capsule"
        assert info.value.message.endswith("pass root_b")


@pytest.mark.parametrize(
    ("value_a", "value_b"),
    [("!!binary aGVsbG8=", "!!binary d29ybGQ="), ("!!set {a}", "!!set {b}")],
    ids=["binary", "set"],
)
def test_binary_and_set_values_are_compared_by_content(
    runs: Path, value_a: str, value_b: str
) -> None:
    for name, value in (("a", value_a), ("b", value_b), ("c", value_a)):
        (runs / name).mkdir()
        (runs / name / "capsule.yaml").write_text(f"run_id: r\nstatus: {value}\n")
    scope = EvidenceScope.from_paths([runs])
    assert "status" in scope.diff_capsules("a", "b")["fields"]["different"]
    assert "status" in scope.diff_capsules("a", "c")["fields"]["same"]


@pytest.mark.parametrize("bad_root", ["0", 9])
def test_a_bad_scope_index_names_its_argument(runs: Path, bad_root: object) -> None:
    write_capsule(runs, "a")
    with pytest.raises(EvidenceToolError) as info:
        EvidenceScope.from_paths([runs]).diff_capsules("a", "a", root_b=bad_root)
    assert info.value.code == "invalid_argument"
    assert info.value.message.startswith("capsule_b: root_b must be")
