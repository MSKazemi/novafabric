"""``POST /api/evidence/cart/preview``: what an export would sign, and the export held to it.

The live counterpart, against a running ``nova serve``, is ``test_export_live_adversarial.py``.
Here: what needs a hand inside the server, such as a capsule edited while it is exported.
"""

from __future__ import annotations

import errno
import json
import sys
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")

from _seal_capsule import seal_in_place  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from novafabric.capture.orchestrator import CaptureOrchestrator  # noqa: E402
from novafabric.evidence.bundle import (  # noqa: E402
    PREDICATE_ENERGY,
    CapsuleChangedError,
    CapsuleSetBundleBuilder,
)
from novafabric.evidence.merkle import capsule_merkle_root  # noqa: E402
from novafabric.evidence.signing import LocalSigner, generate_keypair  # noqa: E402
from novafabric.serve import audit  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402

TOKEN = "server-token-preview-0123456789"
HEADERS = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"}


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    h = tmp_path / "home"
    (h / ".novafabric").mkdir(parents=True)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: h))
    monkeypatch.setenv("NOVAFABRIC_HOME", str(h / ".novafabric"))
    monkeypatch.setenv("NOVAFABRIC_DASHBOARD_AUDIT_FILE", str(h / "dashboard-audit.jsonl"))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(h / "chained-audit.jsonl"))
    monkeypatch.setenv("NOVAFABRIC_EVIDENCE_DIR", str(h / "evidence"))
    monkeypatch.delenv("NOVAFABRIC_CAPSULE_DIR", raising=False)
    return h


@pytest.fixture
def capsules(tmp_path: Path) -> Path:
    base = tmp_path / "runs"
    base.mkdir()
    return base


@pytest.fixture
def client(capsules: Path, home: Path) -> Iterator[TestClient]:
    app = create_app(token=TOKEN, capsule_dir=capsules, static_mounted_by_caller=True)
    with TestClient(app, raise_server_exceptions=False) as c:
        yield c


def _run(capsules: Path) -> str:
    cap = CaptureOrchestrator(base_dir=capsules).run(command=[sys.executable, "-c", "pass"])
    return str(cap.capsule_dir.name)


def _post(client: TestClient, what: str, *refs: str, **extra: Any) -> Any:
    items = [{"kind": "run", "ref": r, "added_at": "2027-01-02T10:00:00Z"} for r in refs]
    return client.post(
        f"/api/evidence/cart/{what}", json={"items": items, **extra}, headers=HEADERS
    )


def _export(client: TestClient, *refs: str, **extra: Any) -> Any:
    return _post(client, "export", *refs, confirmed=True, **extra)


def _bundles(home: Path) -> list[str]:
    folder = home / "evidence"
    return sorted(p.name for p in folder.iterdir()) if folder.is_dir() else []


def test_the_bundle_holds_what_the_preview_named(
    client: TestClient, capsules: Path, tmp_path: Path
) -> None:
    """A sealed capsule with a file added later, beside an unsealed one with energy receipts."""
    sealed, metered = _run(capsules), _run(capsules)
    seal_in_place(capsules / sealed, tmp_path / "seal")
    (capsules / sealed / "added-later.txt").write_text("not covered")
    (capsules / metered / "energy-receipts.jsonl").write_text('{"measurement_source": "x"}\n')

    plan = _post(client, "preview", sealed, metered).json()
    assert plan["exportable"] is True, plan
    by_ref = {c["ref"]: c for c in plan["capsules"]}
    assert by_ref[sealed]["left_out"] == ["added-later.txt"]
    assert by_ref[metered]["left_out"] == []
    assert PREDICATE_ENERGY in by_ref[metered]["statements"]
    assert PREDICATE_ENERGY not in by_ref[sealed]["statements"]

    done = _export(client, sealed, metered, expect=plan["expect"])
    assert done.status_code == 200, done.text
    with zipfile.ZipFile(done.json()["bundle_path"]) as zf:
        manifest = json.loads(zf.read("manifest.json"))
        assert f"run-capsule/{sealed}/added-later.txt" not in zf.namelist()
    assert {s["run_id"]: s["capsule_hash"] for s in manifest["subject"]} == {
        c["run_id"]: c["capsule_hash"] for c in plan["capsules"]
    }
    for capsule in plan["capsules"]:
        folder = f"attestations/{capsule['run_id']}/"
        signed = [
            a["predicate_type"] for a in manifest["attestations"] if a["path"].startswith(folder)
        ]
        assert signed == capsule["statements"]


def test_the_export_refuses_what_the_preview_did_not_show(
    client: TestClient, capsules: Path, home: Path
) -> None:
    a, b = _run(capsules), _run(capsules)
    plan = _post(client, "preview", a).json()
    for refs, named in (((a, b), f"run {b}: not in the preview"), ((b,), f"run {a}: in the")):
        answer = _export(client, *refs, expect=plan["expect"])
        assert answer.status_code == 409, answer.text
        assert answer.json()["error"] == "preview_outdated"
        assert named in "\n".join(answer.json()["changed"])
    assert _bundles(home) == []
    assert not (home / ".novafabric" / "keys").exists(), "a refused export created a key"


def test_a_key_that_appeared_since_the_preview_is_not_used(
    client: TestClient, capsules: Path, home: Path
) -> None:
    run = _run(capsules)
    plan = _post(client, "preview", run).json()
    assert plan["signing_key"]["action"] == "create"
    assert _export(client, run).status_code == 200  # another export makes the key
    before = _bundles(home)
    answer = _export(client, run, expect=plan["expect"])
    assert answer.status_code == 409, answer.text
    assert "signing key" in answer.json()["changed"][0]
    assert _bundles(home) == before


def test_a_single_run_export_and_a_cart_export_write_to_one_folder(
    client: TestClient, capsules: Path, home: Path
) -> None:
    """The one ``NOVAFABRIC_EVIDENCE_DIR`` names, which is the one the Evidence tab lists."""
    run = _run(capsules)
    answer = client.post(f"/api/evidence/{run}", json={"confirmed": True}, headers=HEADERS)
    assert answer.status_code == 200, answer.text
    cart = Path(_export(client, run).json()["bundle_path"])
    assert _bundles(home) == sorted([f"{run}.zip", cart.name])
    assert not (home / ".novafabric" / "evidence").exists()
    listed = client.get("/api/evidence", headers=HEADERS).json()["bundles"]
    assert {b["bundle_id"] for b in listed} == {run, cart.stem}


def test_an_omission_is_shown_and_accepted_explicitly(client: TestClient, capsules: Path) -> None:
    run = _run(capsules)
    plan = _post(client, "preview", run, "no-such-run").json()
    assert plan["exportable"] is False
    assert [u["ref"] for u in plan["unresolved"]] == ["no-such-run"]
    assert _post(client, "preview", run, "no-such-run", accept_unresolved=True).json()[
        "exportable"
    ] is True
    done = _export(client, run, "no-such-run", accept_unresolved=True, expect=plan["expect"])
    assert done.status_code == 200, done.text


def test_an_unusable_signing_key_is_named_before_the_export(
    client: TestClient, capsules: Path, home: Path
) -> None:
    run = _run(capsules)
    key = home / ".novafabric" / "keys" / "signing_key.pem"
    key.parent.mkdir(parents=True)
    key.write_text("not a key")
    for answer in (_post(client, "preview", run), _export(client, run)):
        assert answer.status_code == 500
        assert "loading the signing key failed" in answer.json()["detail"]
        assert str(home) not in answer.text
    assert key.read_text() == "not a key"


def test_a_capsule_edited_while_it_is_exported_is_not_signed(
    client: TestClient, capsules: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The curation record names the digest read first; the bundle must hold those files."""
    run = _run(capsules)
    real = CapsuleSetBundleBuilder._run_policy_gate

    def edited_meanwhile(self: CapsuleSetBundleBuilder, dirs: Any = ()) -> None:
        real(self, dirs)
        with (capsules / run / "trace.jsonl").open("a") as fh:
            fh.write('{"late": true}\n')

    monkeypatch.setattr(CapsuleSetBundleBuilder, "_run_policy_gate", edited_meanwhile)
    answer = _export(client, run)
    assert answer.status_code == 409, answer.text
    assert "changed while it was being exported" in answer.json()["detail"]
    assert _bundles(home) == []


@pytest.fixture
def linked_client(capsules: Path, home: Path, tmp_path: Path) -> Iterator[TestClient]:
    """A server given its capsule directory by a path that goes through a symlink."""
    link = tmp_path / "runs-link"
    link.symlink_to(capsules, target_is_directory=True)
    app = create_app(token=TOKEN, capsule_dir=link, static_mounted_by_caller=True)
    with TestClient(app, raise_server_exceptions=False) as c:
        yield c


def test_a_capsule_dir_behind_a_symlink_previews_and_exports(
    linked_client: TestClient, capsules: Path
) -> None:
    run = _run(capsules)
    answer = _post(linked_client, "preview", run)
    assert answer.status_code == 200, answer.text
    plan = answer.json()
    assert [c["ref"] for c in plan["capsules"]] == [run]
    done = _export(linked_client, run, expect=plan["expect"])
    assert done.status_code == 200, done.text


def test_a_capsule_edited_behind_a_symlinked_capsule_dir_is_not_signed(
    linked_client: TestClient, capsules: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = _run(capsules)
    real = CapsuleSetBundleBuilder._run_policy_gate

    def edited_meanwhile(self: CapsuleSetBundleBuilder, dirs: Any = ()) -> None:
        real(self, dirs)
        with (capsules / run / "trace.jsonl").open("a") as fh:
            fh.write('{"late": true}\n')

    monkeypatch.setattr(CapsuleSetBundleBuilder, "_run_policy_gate", edited_meanwhile)
    answer = _export(linked_client, run)
    assert answer.status_code == 409, answer.text
    assert "changed while it was being exported" in answer.json()["detail"]
    assert _bundles(home) == []


def test_a_builder_given_digests_signs_no_capsule_that_has_none(
    capsules: Path, home: Path, tmp_path: Path
) -> None:
    run, other = _run(capsules), _run(capsules)
    signer = LocalSigner(generate_keypair(tmp_path / "keys")[0])
    output = tmp_path / "bundle.zip"
    builder = CapsuleSetBundleBuilder(
        [capsules / run],
        signer,
        output,
        curation={},
        expected_roots={capsules / other: capsule_merkle_root(capsules / other)},
    )
    with pytest.raises(CapsuleChangedError):
        builder.build()
    assert not output.exists()


def test_an_export_that_fails_on_a_full_disk_is_on_record(
    client: TestClient, capsules: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = _run(capsules)

    def full(self: CapsuleSetBundleBuilder, staging: Path) -> None:
        raise OSError(errno.ENOSPC, "No space left on device", str(staging))

    monkeypatch.setattr(CapsuleSetBundleBuilder, "_zip_staging", full)
    answer = _export(client, run)
    assert answer.status_code == 500
    assert str(home) not in answer.text
    assert _bundles(home) == []
    (record,) = [r for r in audit.read_recent(50) if r["action"] == "evidence_cart_export"]
    assert (record["result"], record["error"]) == ("error", "OSError")
