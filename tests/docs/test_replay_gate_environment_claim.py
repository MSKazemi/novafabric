"""The policy docs say the mutating-replay gate carries the recorded environment.

Regression: the "Environment-conditioned gates" paragraph of
``docs/cli-reference.md`` said the mutating-replay gate "does not yet populate
the field (**planned**)" after the ADR-0126 replay-gate wiring had shipped:
``ReplayEngine`` passes ``deployment_environment_from_capsule()`` into the
``replay_mutating`` policy input, and the ``nova replay --environment`` entry of
the same file already said so. These tests pin the code fact and the doc text
together, so neither can drift alone.
"""

from __future__ import annotations

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
CLI_REFERENCE = REPO_ROOT / "docs" / "cli-reference.md"
REPLAY_ENGINE = REPO_ROOT / "src" / "novafabric" / "replay" / "_engine.py"


def _environment_paragraph() -> str:
    text = CLI_REFERENCE.read_text(encoding="utf-8")
    start = text.index("**Environment-conditioned gates")
    end = text.index("\n---", start)
    return text[start:end]


def test_replay_engine_passes_the_recorded_environment_to_the_gate() -> None:
    source = REPLAY_ENGINE.read_text(encoding="utf-8")
    gate = source[source.index('action="replay_mutating"') :]
    gate = gate[: gate.index("engine.evaluate(")]
    assert "deployment_environment=deployment_environment_from_capsule(" in gate


def test_docs_do_not_call_the_replay_gate_field_planned() -> None:
    paragraph = _environment_paragraph()
    assert "does not yet populate" not in paragraph
    assert "replay_mutating" in paragraph


def test_docs_still_say_no_built_in_gate_uses_it() -> None:
    # The built-in replay_mutating.rego checks roles only; the docs must keep saying so.
    paragraph = _environment_paragraph()
    assert "No built-in gate conditions on it" in paragraph
    rego = (
        REPO_ROOT
        / "src"
        / "novafabric"
        / "policies"
        / "novafabric"
        / "defaults"
        / "replay_mutating.rego"
    ).read_text(encoding="utf-8")
    assert "deployment_environment" not in rego
