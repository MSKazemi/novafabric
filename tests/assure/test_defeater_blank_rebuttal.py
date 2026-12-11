"""A whitespace-only ``resolved_by`` does not rebut a defeater (ADR-0166 D4).

A rebuttal must name the evidence that answers the challenge. The check was a truthiness
test, so ``"   "`` passed: the defeater counted as cleared, its node stopped being defeated,
and ``nova assure-case`` could exit 0 on an argument whose challenge nobody answered.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.assure.defeater import Defeater, DefeaterState, defeated_nodes, rebut
from novafabric.cli.main import app

runner = CliRunner()


@pytest.mark.parametrize("blank", [" ", "\t\n", "   "], ids=["space", "tab-newline", "spaces"])
def test_a_blank_resolved_by_cannot_build_a_rebutted_defeater(blank: str) -> None:
    with pytest.raises(ValueError, match="resolved_by"):
        Defeater(
            id="D1", target_node_id="G1", statement="x",
            state=DefeaterState.rebutted, resolved_by=blank,
        )


@pytest.mark.parametrize("blank", [" ", "\t"])
def test_rebut_refuses_blank_evidence(blank: str) -> None:
    d = Defeater(id="D1", target_node_id="G1", statement="x")

    with pytest.raises(ValueError, match="resolved_by"):
        rebut(d, resolved_by=blank)


def test_padded_evidence_still_rebuts() -> None:
    d = rebut(Defeater(id="D1", target_node_id="G1", statement="x"), resolved_by=" d1 ")

    assert d.state is DefeaterState.rebutted
    assert defeated_nodes([d]) == set()


def test_withdrawn_and_open_defeaters_need_no_evidence() -> None:
    withdrawn = Defeater(
        id="D1", target_node_id="G1", statement="x",
        state=DefeaterState.withdrawn, resolved_by=" ",
    )
    still_open = Defeater(id="D2", target_node_id="G1", statement="y", resolved_by=" ")

    assert defeated_nodes([withdrawn, still_open]) == {"G1"}


def test_assure_case_exits_two_on_a_blank_rebuttal(tmp_path: Path) -> None:
    doc = tmp_path / "case.json"
    doc.write_text(
        json.dumps(
            {
                "case": {
                    "case_id": "C1",
                    "nodes": [{"id": "G1", "type": "goal", "statement": "safe"}],
                },
                "defeaters": [
                    {
                        "id": "D1", "target_node_id": "G1", "statement": "x",
                        "state": "rebutted", "resolved_by": "  ",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    result = runner.invoke(app, ["assure-case", str(doc)])

    assert isinstance(result.exception, SystemExit), repr(result.exception)
    assert result.exit_code == 2, result.output  # was 0: the challenge read as answered
