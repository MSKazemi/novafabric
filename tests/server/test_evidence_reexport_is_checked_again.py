"""``POST /v0/evidence`` builds and checks a bundle on every request.

The route used to answer a second export of a run with the bundle of the first,
before looking at the request or the capsule: ``require_seal`` was ignored, and a
capsule changed since (redacted, or with a broken seal) was never read again.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from .test_evidence_failed_exports_leave_no_entry import (  # noqa: E402
    CLEAN_RUN,
    _fresh_bundle_registry,  # noqa: F401
    _registry,
    client,  # noqa: F401
)


def test_require_seal_applies_after_an_earlier_export(client: TestClient) -> None:  # noqa: F811
    first = client.post("/v0/evidence", json={"run_id": CLEAN_RUN})
    assert first.status_code == 202, first.text

    again = client.post("/v0/evidence", json={"run_id": CLEAN_RUN, "require_seal": True})

    assert again.status_code == 409, again.text
    assert list(_registry()) == [first.json()["bundle_id"]]


def test_a_second_export_holds_the_capsule_as_it_is_now(
    client: TestClient,  # noqa: F811
    tmp_path: Path,
) -> None:
    first = client.post("/v0/evidence", json={"run_id": CLEAN_RUN}).json()
    (tmp_path / "runs" / CLEAN_RUN / "outputs" / "late.txt").write_text("added later\n" * 500)

    resp = client.post("/v0/evidence", json={"run_id": CLEAN_RUN})

    assert resp.status_code == 202, resp.text
    second: dict[str, Any] = resp.json()
    assert second["bundle_id"] != first["bundle_id"]
    assert second["size_bytes"] != first["size_bytes"]
    # One file per run: the earlier id would now serve the new bytes, so it is gone.
    assert list(_registry()) == [second["bundle_id"]]
    assert client.get(f"/v0/evidence/{first['bundle_id']}/download").status_code == 404
    download = client.get(f"/v0/evidence/{second['bundle_id']}/download")
    assert len(download.content) == second["size_bytes"]
