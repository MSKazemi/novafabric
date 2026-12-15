"""The replay-attestation Rego gate is described as what it is: a library policy.

Nothing in ``src`` calls ``build_replay_gate_input``, so the gate is not an automatic check on
any CLI or server flow. This test fails when a caller appears, so the docs that say "planned"
are updated with it, and fails when those docs lose the statement.
"""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src" / "novafabric"


def test_no_production_code_builds_the_replay_gate_input() -> None:
    callers = sorted(
        p.relative_to(SRC).as_posix()
        for p in SRC.rglob("*.py")
        if p.name != "replay_gate.py" and "build_replay_gate_input" in p.read_text()
    )
    assert callers == [], (
        f"{callers} now call build_replay_gate_input: update the enforcement-surfaces text in "
        "CHANGELOG.md, docs/cli-reference.md, evidence/replay_gate.py and the Rego header, then "
        "this test"
    )


def test_the_docs_say_the_gate_is_library_only() -> None:
    for rel in ("CHANGELOG.md", "docs/cli-reference.md"):
        text = " ".join((ROOT / rel).read_text().split())
        assert "no CLI" in text and "build_replay_gate_input" in text, rel
    for rel in (
        "src/novafabric/evidence/replay_gate.py",
        "src/novafabric/policies/novafabric/defaults/replay_attestation.rego",
    ):
        text = (ROOT / rel).read_text().lower()
        assert "no cli command or server route" in text, rel
