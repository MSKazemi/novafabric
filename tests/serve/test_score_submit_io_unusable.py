# Copyright 2024 NovaFabric Contributors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""``POST /api/runs/{run_id}/scores``: an I/O failure is a 422 with an audit entry.

Before, an unreadable ``scores.jsonl`` or a full disk escaped the submission core
as a bare ``OSError``: a 500, and no ``score_submit`` "error" entry in the audit
log. Now it is ``CapsuleUnusableError``, which the endpoint already maps to 422
and audits, and the detail names the file, never the server's capsule path.
"""

from __future__ import annotations

import errno
import json
from pathlib import Path
from typing import Any, Iterator

import pytest
import yaml

pytest.importorskip("fastapi")
pytest.importorskip("starlette")

from fastapi.testclient import TestClient  # noqa: E402

import novafabric.eval.score_submission as score_submission  # noqa: E402
from novafabric.eval import score_store
from novafabric.eval.scores import SCORES_FILENAME  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402

VALID_TOKEN = "test-token-1234567890abcdef"
HEADERS = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {VALID_TOKEN}"}
RUN_ID = "01TEST00000000000000000001"
_SPAN = "sha256:" + "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08"
_CARD = "sha256:" + "60303ae22b998861bce3b28f33eec1be758a213c86c93c076dbe9f558c11c752"


@pytest.fixture(autouse=True)
def iso_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "nfhome"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.delenv("NOVAFABRIC_CAPSULE_DIR", raising=False)
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))


@pytest.fixture
def capsule_dir(tmp_path: Path) -> Path:
    base = tmp_path / "runs"
    cdir = base / RUN_ID
    cdir.mkdir(parents=True)
    (cdir / "capsule.yaml").write_text(yaml.safe_dump({
        "schema_version": "0.1.0",
        "run_id": RUN_ID,
        "created_at": "2026-07-15T00:00:00+00:00",
        "status": "success",
    }))
    (cdir / "trace.jsonl").write_text(
        json.dumps({"span_id": "root", "span_digest": _SPAN}) + "\n"
    )
    return base


@pytest.fixture
def client(capsule_dir: Path, tmp_path: Path) -> Iterator[TestClient]:
    app = create_app(
        token=VALID_TOKEN,
        capsule_dir=capsule_dir,
        db_path=tmp_path / "registry.db",
        static_dir=None,
    )
    with TestClient(app, raise_server_exceptions=False) as c:
        yield c


def _body() -> dict[str, Any]:
    return {
        "name": "answer_correct",
        "value": 0.87,
        "value_type": "numeric",
        "source": "code",
        "evaluator_id": "ci://acme/repo#judge@v3",
        "subject": _SPAN,
        "eval_card_digest": _CARD,
    }


def _post(client: TestClient) -> Any:
    return client.post(f"/api/runs/{RUN_ID}/scores", json=_body(), headers=HEADERS)


def _error_audits() -> list[dict[str, Any]]:
    from novafabric.serve import audit

    return [
        r for r in audit.read_recent()
        if r.get("action") == "score_submit" and r.get("result") == "error"
    ]


def test_unreadable_scores_log_is_422_and_audited(
    client: TestClient, capsule_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _read(*_args: object, **_kwargs: object) -> object:
        raise PermissionError(
            errno.EACCES, "Permission denied", str(capsule_dir / RUN_ID / SCORES_FILENAME)
        )

    monkeypatch.setattr(score_submission, "capsule_scores", _read)
    resp = _post(client)
    assert resp.status_code == 422, resp.text
    assert "Permission denied" in resp.text
    assert str(tmp_path) not in resp.text
    audits = _error_audits()
    assert audits, "a failed submission must leave an audit 'error' entry"
    assert str(tmp_path) not in audits[0].get("error", "")


def test_full_disk_on_append_is_422_and_nothing_written(
    client: TestClient, capsule_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _append(*_args: object, **_kwargs: object) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(score_store, "append_score", _append)
    resp = _post(client)
    assert resp.status_code == 422, resp.text
    assert "No space left on device" in resp.text
    assert not (capsule_dir / RUN_ID / SCORES_FILENAME).exists()
    assert _error_audits()


def test_success_is_still_201(client: TestClient) -> None:
    assert _post(client).status_code == 201
