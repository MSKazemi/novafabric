"""In the evidence folder, ``POST /api/evidence/{run_id}`` writes ``<run_id>.zip`` only.

The list, detail and download routes find a bundle by its file name there.
"""

from __future__ import annotations

import json
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
import yaml

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric import _paths  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402
from novafabric.serve.evidence_verify import bundle_output_refusal  # noqa: E402

TOKEN = "test-token-" + "1234567890abcdef"
HEADERS = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"}
EXAMPLE = Path(__file__).resolve().parents[2] / "examples" / "capsules" / "minimal-run"


@dataclass
class Env:
    client: TestClient
    home: Path
    operate: dict[str, str]

    @property
    def evidence(self) -> Path:
        return self.home / "evidence"

    def export(self, run_id: str, output: object = None) -> Any:
        body: dict[str, object] = {"confirmed": True}
        if output is not None:
            body["output_path"] = str(output)
        return self.client.post(f"/api/evidence/{run_id}", headers=self.operate, json=body)


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    home = tmp_path / "nf"
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    runs = tmp_path / "runs"
    for name in ("run-a", "run-b"):
        shutil.copytree(EXAMPLE, runs / name)
        manifest = runs / name / "capsule.yaml"
        data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
        data["run_id"] = name
        manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
    app = create_app(token=TOKEN, capsule_dir=runs, db_path=tmp_path / "r.db", static_dir=None)
    with TestClient(app) as client:
        minted = client.post(
            "/api/admin/tokens",
            headers=HEADERS,
            json={"scope": "operate", "subject": "exporter", "confirmed": True},
        )
        assert minted.status_code == 200, minted.text
        operate = {**HEADERS, "Authorization": f"Bearer {minted.json()['token']}"}
        yield Env(client, home, operate)


def _bundle_of_a(env: Env) -> bytes:
    """Run A exported, then put under a legal hold."""
    from novafabric.retention.holds import place_hold

    response = env.export("run-a")
    assert response.status_code == 200, response.text
    place_hold("other", "case 1", actor="t")
    return (env.evidence / "run-a.zip").read_bytes()


@pytest.mark.parametrize(
    "name", ["run-a.zip", "RUN-B.zip", "run-b.ZIP", "report.zip", "sub/run-a.zip"]
)
def test_another_name_in_the_evidence_folder_is_refused(env: Env, name: str) -> None:
    before = _bundle_of_a(env)
    response = env.export("run-b", env.evidence / name)
    assert response.status_code == 409, response.text
    assert "<run_id>.zip" in response.json()["detail"]
    assert str(env.home) not in response.text
    assert (env.evidence / "run-a.zip").read_bytes() == before
    assert sorted(p.name for p in env.evidence.rglob("*.zip")) == ["run-a.zip"]


@pytest.mark.parametrize("through", ["file", "folder"])
def test_a_link_into_the_evidence_folder_is_followed_first(env: Env, through: str) -> None:
    before = _bundle_of_a(env)
    exports = env.home / "exports"
    exports.mkdir(exist_ok=True)
    if through == "file":
        (exports / "run-b.zip").symlink_to(env.evidence / "run-a.zip")
        output = "run-b.zip"
    else:
        (exports / "linked").symlink_to(env.evidence)
        output = "linked/run-a.zip"
    response = env.export("run-b", output)
    assert response.status_code == 409, response.text
    assert (env.evidence / "run-a.zip").read_bytes() == before


def test_no_folder_takes_the_name_of_a_bundle(env: Env) -> None:
    response = env.export("run-b", env.evidence / "run-a.zip" / "run-b.zip")
    assert response.status_code == 409, response.text
    assert not (env.evidence / "run-a.zip").exists()
    assert env.export("run-a").status_code == 200


def test_a_folder_that_does_not_exist_yet_is_held_to_the_same_names(env: Env) -> None:
    assert not env.evidence.exists()
    response = env.export("run-b", env.evidence / "run-a.zip")
    assert response.status_code == 409, response.text
    assert not env.evidence.exists()


@pytest.mark.parametrize("name", ["run-b.zip", "kept/run-b.zip"])
def test_the_run_s_own_name_is_written(env: Env, name: str) -> None:
    response = env.export("run-b", env.evidence / name)
    assert response.status_code == 200, response.text
    assert (env.evidence / name).read_bytes()[:2] == b"PK"


def test_any_name_outside_the_evidence_folder_is_written(env: Env) -> None:
    before = _bundle_of_a(env)
    response = env.export("run-b", "run-a.zip")  # relative: the exports folder
    assert response.status_code == 200, response.text
    assert (env.home / "exports" / "run-a.zip").read_bytes()[:2] == b"PK"
    assert (env.evidence / "run-a.zip").read_bytes() == before


def test_the_refusal_is_in_the_audit_log(env: Env) -> None:
    _bundle_of_a(env)
    assert env.export("run-b", env.evidence / "run-a.zip").status_code == 409
    entries = [
        json.loads(line)
        for line in _paths.dashboard_audit_path().read_text(encoding="utf-8").splitlines()
    ]
    last = [e for e in entries if e["action"] == "export_evidence"][-1]
    assert last["result"] == "error"
    assert last["args"]["run_id"] == "run-b"
    assert "<run_id>.zip" in last["error"]


def test_a_second_spelling_of_the_folder_counts(tmp_path: Path) -> None:
    """Stands in for a file system on which two spellings name one folder."""
    real = tmp_path / "evidence"
    real.mkdir()
    other = tmp_path / "other"
    other.symlink_to(real)  # unresolved on purpose: only the same-directory check sees it
    assert bundle_output_refusal(other / "run-a.zip", "run-b", real) is not None
    assert bundle_output_refusal(other / "run-b.zip", "run-b", real) is None
    assert bundle_output_refusal(tmp_path / "run-a.zip", "run-b", real) is None
