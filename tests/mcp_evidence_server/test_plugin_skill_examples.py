"""The audit skill's two worked examples match what the real server returns (#247).

``integrations/claude-plugin/skills/novafabric-audit/SKILL.md`` shows a tampered-capsule
``verify_capsule`` result and a zero-call ``get_capsule_summary`` result. An example that
drifts from the server would teach Claude Code to read a field that is not there, so each
example is built here from a real capsule and compared: every field the example shows must
exist in the real result with the same value (error text is compared by what it names).
No network, model API or Claude Code binary is involved.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

from novafabric.mcp.evidence_tools import SUMMARY_FIELDS, EvidenceScope

from .conftest import write_capsule

SKILL = (
    Path(__file__).resolve().parents[2]
    / "integrations"
    / "claude-plugin"
    / "skills"
    / "novafabric-audit"
    / "SKILL.md"
)


def skill_examples() -> list[dict[str, Any]]:
    """The JSON blocks of the skill, in file order."""
    text = SKILL.read_text(encoding="utf-8")
    return [json.loads(b) for b in re.findall(r"^```json\n(.*?)\n```", text, re.M | re.S)]


def mismatches(example: dict[str, Any], real: dict[str, Any]) -> list[str]:
    """Where *example* shows a field the real result lacks, or a different value."""
    problems: list[str] = []
    for key, shown in example.items():
        if key not in real:
            problems.append(f"{key}: not in the real result")
        elif isinstance(shown, dict):
            problems.extend(f"{key}.{p}" for p in mismatches(shown, real[key]))
        elif key == "errors":
            for text in shown:
                if not any(_names_same_file(text, actual) for actual in real[key]):
                    problems.append(f"errors: nothing like {text!r} in {real[key]!r}")
        elif shown != real[key]:
            problems.append(f"{key}: example {shown!r}, real {real[key]!r}")
    return problems


def _names_same_file(example: str, actual: str) -> bool:
    names = set(re.findall(r"[\w.-]+\.(?:jsonl|yaml|json)", example))
    return bool(names) and names <= set(re.findall(r"[\w.-]+\.(?:jsonl|yaml|json)", actual))


def test_the_skill_has_the_two_examples() -> None:
    assert len(skill_examples()) == 2


def test_the_tamper_example_matches_a_real_failed_verification(
    tmp_path: Path, sealed: Callable[[Path, str], Path]
) -> None:
    runs = tmp_path / "runs"
    runs.mkdir()
    capsule = sealed(runs, "r1")
    with (capsule / "model-calls.jsonl").open("a") as fh:
        fh.write("{}\n")
    real = EvidenceScope.from_paths([runs]).verify_capsule("r1")
    tamper = skill_examples()[0]
    assert tamper["valid"] is False  # the example is a failure, not a pass
    assert mismatches(tamper, real) == []


def test_the_zero_call_example_matches_a_real_summary(tmp_path: Path) -> None:
    runs = tmp_path / "runs"
    runs.mkdir()
    write_capsule(runs, "r1", model_call_count=0)
    real = EvidenceScope.from_paths([runs]).get_capsule_summary("r1")
    zero = skill_examples()[1]
    assert zero["fields"]["model_call_count"] == 0
    assert mismatches(zero, real) == []


#: Backticked lower-case names in the skills that are not result fields: tool names and
#: arguments, error codes, event types, values and modes. Anything else must be a key the
#: tools really return, so a renamed field fails here.
NOT_RESULT_FIELDS = frozenset(
    {
        "list_capsules",
        "get_capsule_summary",
        "diff_capsules",
        "get_capsule_lineage",
        "verify_capsule",
        "verify_bundle",
        "replay_support",
        "bundle",
        "ambiguous_bundle",
        "bundle_not_found",
        "bundle_unreadable",
        "scope_unreadable",
        "capsule",
        "capsule_a",
        "capsule_b",
        "root_a",
        "root_b",
        "cursor",
        "limit",
        "root",
        "error.code",
        "ambiguous_capsule",
        "busy",
        "capsule_not_found",
        "capsule_unreadable",
        "internal_error",
        "invalid_argument",
        "outside_scope",
        "response_too_large",
        "timeout",
        "capsule.validated",
        "ops.seal.verify_failed",
        "mocked",
        "false",
        "none",
        "success",
    }
)


def _skill_field_names() -> set[str]:
    names: set[str] = set()
    for skill in ("novafabric-audit", "novafabric-debug"):
        text = (SKILL.parents[1] / skill / "SKILL.md").read_text(encoding="utf-8")
        text = re.sub(r"^```.*?^```", "", text, flags=re.M | re.S)
        names.update(re.findall(r"`([a-z][a-z_.]*)(?::[^`]*)?`", text))
    return names - NOT_RESULT_FIELDS


def test_every_result_field_the_skills_name_is_returned(
    tmp_path: Path, sealed: Callable[[Path, str], Path]
) -> None:
    runs = tmp_path / "runs"
    runs.mkdir()
    sealed(runs, "r1")
    scope = EvidenceScope.from_paths([runs])
    diff = scope.diff_capsules("r1", "r1")
    keys = (
        set(scope.verify_capsule("r1"))
        | set(scope.get_capsule_summary("r1"))
        | set(scope.list_capsules())
        | set(diff)
        | set(scope.get_capsule_lineage("r1"))
        | {f"{part}.{key}" for part in ("fields", "evidence_files") for key in diff[part]}
    )
    keys |= {f"fields.{name}" for name in SUMMARY_FIELDS}
    # Some fields are returned only for a capsule that has the problem they name.
    removed = sealed(runs, "r2")
    (removed / ".seal").rename(removed / ".seal.unsealed-20260101T000000Z")
    keys |= set(scope.verify_capsule("r2"))
    names = _skill_field_names()
    assert {"valid", "sealed", "identity_trust", "fields.status"} <= names  # non-vacuity
    assert names - keys == set()


def test_the_events_the_skills_warn_about_are_the_ones_the_cli_emits() -> None:
    src = Path(__file__).resolve().parents[2] / "src" / "novafabric"
    validate = (src / "cli" / "validate.py").read_text(encoding="utf-8")
    sources = (src / "events" / "sources.py").read_text(encoding="utf-8")
    assert 'event_type="capsule.validated"' in validate
    assert 'event_type="ops.seal.verify_failed",\n        severity="critical"' in sources
    assert "emit_seal_verify_failed_alert" in (src / "cli" / "verify.py").read_text(
        encoding="utf-8"
    )


def test_the_comparison_rejects_an_invented_field_and_a_wrong_value() -> None:
    real = {"valid": False, "errors": ["model-calls.jsonl: x"], "fields": {"status": "ok"}}
    assert mismatches({"valid": False, "errors": ["model-calls.jsonl: y"]}, real) == []
    assert mismatches({"verdict": "bad"}, real) == ["verdict: not in the real result"]
    assert mismatches({"valid": True}, real) == ["valid: example True, real False"]
    assert mismatches({"fields": {"status": "bad"}}, real) == [
        "fields.status: example 'bad', real 'ok'"
    ]
    assert mismatches({"errors": ["other.jsonl: y"]}, real) != []
