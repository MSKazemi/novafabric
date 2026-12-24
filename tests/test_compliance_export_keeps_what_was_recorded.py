"""PROV-N, DSAR and system-card exports neither invent nor drop what was recorded."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from novafabric.compliance.export.prov_n import export_prov_n
from novafabric.compliance.governance.dsar import assemble_dsar
from novafabric.compliance.system_card import SystemCardError, SystemCardGenerator


def _capsule(tmp_path: Path, manifest: str, calls: str = "") -> Path:
    (tmp_path / "capsule.yaml").write_text(manifest, encoding="utf-8")
    (tmp_path / "model-calls.jsonl").write_text(calls, encoding="utf-8")
    return tmp_path


def test_prov_n_does_not_turn_manifest_values_into_statements(tmp_path: Path) -> None:
    capsule = _capsule(
        tmp_path,
        'run_id: r1\ncreated_at: "2026-01-01T00:00:00Z, -)\\n  used(nf:x; nf:a, nf:b)"\n'
        'command: [python, -c, "a=1\\n  used(nf:y; nf:a, nf:b)"]\n',
    )
    lines = export_prov_n(capsule).splitlines()
    assert not [line for line in lines if line.lstrip().startswith("used(")]
    assert any(r"a=1\n  used(nf:y" in line for line in lines)


def test_prov_n_keeps_a_real_timestamp(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path, 'run_id: r1\ncreated_at: "2026-01-01T00:00:00.5+01:00"\n')
    assert "activity(nf:r1, 2026-01-01T00:00:00.5+01:00, -" in export_prov_n(capsule)


def test_dsar_keeps_every_category_of_a_repeated_capsule() -> None:
    package = assemble_dsar(
        "h",
        [
            {"capsule_id": "c", "categories": ["health"]},
            {"capsule_id": "c", "categories": ["email"]},
        ],
    )
    assert [capsule.categories for capsule in package.capsules] == [["email", "health"]]


def test_dsar_refuses_records_that_disagree() -> None:
    with pytest.raises(ValueError, match="disagree"):
        assemble_dsar(
            "h",
            [{"capsule_id": "c", "purpose": "billing"}, {"capsule_id": "c", "purpose": "ads"}],
        )


def test_system_card_refuses_a_torn_model_call(tmp_path: Path) -> None:
    good = json.dumps({"gen_ai.request.model": "small"}) + "\n"
    capsule = _capsule(tmp_path, "run_id: r1\n", good + '{"gen_ai.request.model": "big\n')
    with pytest.raises(SystemCardError, match="line 2"):
        SystemCardGenerator().build_card(capsule)


def test_system_card_names_the_models_of_an_intact_stream(tmp_path: Path) -> None:
    good = json.dumps({"gen_ai.request.model": "small"}) + "\n\n"
    card = SystemCardGenerator().build_card(_capsule(tmp_path, "run_id: r1\n", good))
    assert card["model"]["models"] == ["small"]
