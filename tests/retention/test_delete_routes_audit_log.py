"""The server and dashboard delete routes when an audit log fails.

A log that cannot be opened is a 503 before anything is done. A record lost after the
delete does not lose what the delete left behind.
"""

from __future__ import annotations

import errno
import os
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")

from novafabric.retention.holds import place_hold  # noqa: E402
from novafabric.serve import audit as serve_audit  # noqa: E402
from retention.test_delete_routes_clear_rows import RUN, _delete, _seed  # noqa: E402


@pytest.mark.parametrize("held", [False, True], ids=["deletable", "held"])
@pytest.mark.parametrize("route", ["dashboard", "v0"])
def test_a_log_that_cannot_be_opened_is_a_503_and_nothing_is_done(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, route: str, held: bool
) -> None:
    capsules = _seed(tmp_path, monkeypatch)
    log = tmp_path / "dashboard-audit.jsonl"
    log.mkdir()  # a directory stands in the log's place
    monkeypatch.setenv("NOVAFABRIC_DASHBOARD_AUDIT_FILE", str(log))
    if held:
        place_hold("prod", reason="case", actor="t")

    answer = _delete(tmp_path, capsules, route)

    assert answer.status_code == 503, answer.text
    if route == "v0":
        assert answer.json()["error"]["code"] == "audit_unavailable"
    else:
        assert "audit log cannot be written" in answer.json()["detail"]
    assert (capsules / RUN / "capsule.yaml").is_file()


@pytest.mark.parametrize("route", ["dashboard", "v0"])
def test_a_lost_record_still_says_what_the_delete_left(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, route: str
) -> None:
    capsules = _seed(tmp_path, monkeypatch)
    monkeypatch.setenv("NOVA_KG_PATH", str(tmp_path / "not-mounted" / "kg.kuzu"))

    def full(**_kwargs: Any) -> None:
        raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))

    monkeypatch.setattr(serve_audit, "append", full)

    answer = _delete(tmp_path, capsules, route)

    assert not (capsules / RUN).exists()
    assert answer.status_code == 500, answer.text
    if route == "v0":
        error = answer.json()["error"]
        assert error["code"] == "audit_append_failed"
        assert error["details"] == {"run_id": RUN, "not_erased": ["knowledge-graph"]}
    else:
        detail = answer.json()["detail"]
        assert detail.startswith("audit_append_failed: the capsule was deleted")
        assert detail.endswith("; these stores may still hold the run: knowledge-graph")
