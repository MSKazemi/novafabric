"""GET /api/governance/classify: what it classifies from, and what it says."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.cli.main import app as cli_app  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402

RUN = "01JCLASSIFYINPUT0000000000"
AUTH = {"host": "127.0.0.1:4321", "Authorization": "Bearer t"}
VOCABULARIES = {
    "eu-ai-act/2024.1.0": "eu-ai-act:",
    "nist-ai-rmf/1.0.0": "nist-rmf:",
    "omb-m-24-10/1.0.0": "omb-m24-10:",
}
DECLARED = f"run_id: {RUN}\nasset:\n  domain: general\n  description: a chat helper\n"


def _classify(tmp_path: Path, manifest: str | None, **params: str):  # type: ignore[no-untyped-def]
    capsule = tmp_path / "runs" / RUN
    capsule.mkdir(parents=True)
    if manifest is not None:
        (capsule / "capsule.yaml").write_text(manifest, encoding="utf-8")
    app = create_app(token="t", capsule_dir=tmp_path / "runs", db_path=tmp_path / "r.db")
    return TestClient(app, raise_server_exceptions=False).get(
        "/api/governance/classify", params={"run_id": RUN, **params}, headers=AUTH
    )


@pytest.mark.parametrize(
    "manifest",
    ["a: [unclosed", "when: 2026-13-45", "- a\n- list\n", "just text", ""],
    ids=["unclosed", "bad-date", "list", "scalar", "empty"],
)
def test_a_manifest_that_is_not_a_yaml_mapping_is_400(tmp_path: Path, manifest: str) -> None:
    r = _classify(tmp_path, manifest)

    assert r.status_code == 400, r.text
    assert "capsule.yaml" in r.json()["detail"]
    assert str(tmp_path) not in r.text


def test_a_run_without_a_manifest_is_404(tmp_path: Path) -> None:
    r = _classify(tmp_path, None)

    assert r.status_code == 404, r.text


@pytest.mark.parametrize(
    ("asset", "named"),
    [
        (None, ["asset.domain", "asset.description"]),
        ({"description": "a helper"}, ["asset.domain"]),
        ({"domain": "finance"}, ["asset.description"]),
        ({"domain": " ", "description": "a helper"}, ["asset.domain"]),
        ({"domain": "finance", "description": ["x"]}, ["asset.description"]),
        ("finance", ["asset"]),
        (
            {"domain": "finance", "description": "d", "uses_biometrics": "perhaps"},
            ["uses_biometrics"],
        ),
    ],
    ids=["no-asset", "no-domain", "no-description", "blank", "list", "not-a-map", "bad-value"],
)
def test_no_tier_without_a_declared_system(
    tmp_path: Path, asset: Any, named: list[str]
) -> None:
    manifest: dict[str, Any] = {"run_id": RUN, "command": ["python", "agent.py"]}
    if asset is not None:
        manifest["asset"] = asset

    r = _classify(tmp_path, yaml.safe_dump(manifest))

    assert r.status_code == 422, r.text
    assert "result" not in r.json()
    for name in named:
        assert name in r.json()["detail"]
    assert "perhaps" not in r.text


@pytest.mark.parametrize(
    "asset",
    [
        {"domain": "general", "description": "a chat helper"},
        {"domain": "employment", "description": "ranks job applicants for recruitment"},
        {
            "domain": "law_enforcement",
            "description": "real-time surveillance of a public space",
            "deployment_context": "street cameras",
            "uses_biometrics": True,
        },
    ],
    ids=["general", "employment", "biometric"],
)
def test_the_result_is_the_one_the_cli_gives(tmp_path: Path, asset: dict[str, Any]) -> None:
    manifest = yaml.safe_dump({"run_id": RUN, "asset": asset})

    r = _classify(tmp_path, manifest)
    cli = CliRunner().invoke(
        cli_app, ["classify", "from-capsule", str(tmp_path / "runs" / RUN), "--json"]
    )

    assert r.status_code == 200, r.text
    assert r.json()["result"] == json.loads(cli.stdout)


@pytest.mark.parametrize("vocabulary", VOCABULARIES)
def test_the_requested_vocabulary_is_among_those_applied(
    tmp_path: Path, vocabulary: str
) -> None:
    r = _classify(tmp_path, DECLARED, vocabulary=vocabulary)

    assert r.status_code == 200, r.text
    assert VOCABULARIES[vocabulary] in r.json()["result"]["vocabulary_version"]


def test_the_note_names_a_command_that_exists(tmp_path: Path) -> None:
    note = _classify(tmp_path, DECLARED).json()["note"]

    assert "--vocabulary" not in note
    assert "nova classify run --input" in note
