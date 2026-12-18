"""The replay-attestation Rego gate is described as what it is: a library policy.

Nothing in the product calls ``build_replay_gate_input``, so the gate is not an automatic check
on any CLI or server flow. This test fails when a caller appears (in ``src``, ``scripts``,
``integrations`` or the dashboard sources), so the docs that say "planned" are updated with it;
it fails when those docs lose the statement; and when a doc pairs the gate with "default gate"
or "automatically enforced".
"""

from __future__ import annotations

import re
from pathlib import Path

from _changelog import changelog_text, changelog_texts

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src" / "novafabric"
GATE_MODULE = SRC / "evidence" / "replay_gate.py"
SEARCHED = (
    (SRC, "*.py"),
    (ROOT / "scripts", "*.py"),
    (ROOT / "scripts", "*.sh"),
    (ROOT / "integrations", "*.py"),
    (ROOT / "integrations", "*.ts"),
    (ROOT / "ui" / "dashboard" / "src", "*.ts"),
    (ROOT / "ui" / "dashboard" / "src", "*.tsx"),
)


def test_the_gate_input_builder_still_exists_under_its_name() -> None:
    assert "def build_replay_gate_input" in GATE_MODULE.read_text()


def test_no_product_code_builds_the_replay_gate_input() -> None:
    scanned = 0
    callers: list[str] = []
    for base, pattern in SEARCHED:
        for path in base.rglob(pattern) if base.is_dir() else []:
            if "node_modules" in path.parts or path == GATE_MODULE:
                continue
            scanned += 1
            if "build_replay_gate_input" in path.read_text(errors="ignore"):
                callers.append(path.relative_to(ROOT).as_posix())
    assert scanned > 1000, f"the scan found only {scanned} files; the search roots moved"
    assert callers == [], (
        f"{callers} now call build_replay_gate_input: update the enforcement-surfaces text in "
        "CHANGELOG.md, docs/cli-reference.md, evidence/replay_gate.py and the Rego header, then "
        "this test"
    )


def test_the_docs_say_the_gate_is_library_only() -> None:
    # The changelog's entry may still be a pending ``changelog.d`` fragment before the fold.
    surfaces = {
        "CHANGELOG.md": changelog_text(ROOT),
        "docs/cli-reference.md": (ROOT / "docs/cli-reference.md").read_text(),
    }
    for rel, raw in surfaces.items():
        text = " ".join(raw.split())
        assert "no CLI" in text and "build_replay_gate_input" in text, rel
    for rel in (
        "src/novafabric/evidence/replay_gate.py",
        "src/novafabric/policies/novafabric/defaults/replay_attestation.rego",
    ):
        text = (ROOT / rel).read_text().lower()
        assert "library-only" in text and "no cli command or server route" in text, rel


def test_no_doc_calls_the_replay_gate_a_default_or_automatic_gate() -> None:
    offenders: list[str] = []
    pages = {
        path.relative_to(ROOT).as_posix(): path.read_text()
        for path in sorted((ROOT / "docs").rglob("*.md"))
        if "releases" not in path.parts  # release notes are history
    }
    for n, text in enumerate(changelog_texts(ROOT)):
        pages["CHANGELOG.md" if n == 0 else f"changelog.d fragment {n}"] = text
    for name, text in pages.items():
        for paragraph in re.split(r"\n\s*\n", text):
            flat = " ".join(paragraph.lower().split())
            if ("replay_attestation" in flat or "replay-attestation" in flat) and (
                "default gate" in flat or "automatically enforced" in flat
            ):
                offenders.append(name)
    assert offenders == [], offenders
