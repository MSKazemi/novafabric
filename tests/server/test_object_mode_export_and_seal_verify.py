"""Evidence export and seal verification when capsules live in an object store.

Both routes read a capsule as files, so with the S3 store they work on the checked
temporary copy that ``CapsuleStore.materialize`` lends, and their answer must equal
the filesystem server's for the same capsule. Where the store cannot answer or what
it holds fails a check, they fail closed: 503 or 500, never "not found", never a
bundle built from partial content, and never a read of a local directory that holds
the same run id.
"""

from __future__ import annotations

import asyncio
import io
import json
import stat
import time
import zipfile
from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

import httpx  # noqa: E402
from _sealed_capsule import seal_home, sealed_capsule, tree  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from novafabric.server.app import create_app  # noqa: E402
from novafabric.server.config import ServerConfig  # noqa: E402
from novafabric.server.routes import evidence  # noqa: E402
from novafabric.storage.nova_object_store import NovaObjectStore  # noqa: E402

from ._fake_s3 import FakeClientError, FakeS3  # noqa: E402


@pytest.fixture
def bucket(monkeypatch: pytest.MonkeyPatch) -> FakeS3:
    fake = FakeS3()
    monkeypatch.setattr(NovaObjectStore, "_get_client", lambda _self: fake)
    return fake


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "home"
    seal_home(path, monkeypatch)
    monkeypatch.delenv("NOVAFABRIC_CAPSULE_DIR", raising=False)
    return path


@pytest.fixture(autouse=True)
def _no_bundles() -> Iterator[None]:
    evidence._BUNDLES.clear()
    yield
    evidence._BUNDLES.clear()


def _client(tmp_path: Path, *, s3: bool) -> TestClient:
    extra: dict[str, Any] = {"capsule_store": {"backend": "s3", "bucket": "evidence"}} if s3 else {}
    config = ServerConfig(
        db_path=str(tmp_path / ("s3.db" if s3 else "fs.db")), insecure_no_auth=True, **extra
    )
    return TestClient(create_app(config), raise_server_exceptions=False)


def _zip_of(capsule: Path) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for path in sorted(capsule.rglob("*")):
            if path.is_file():
                zf.write(path, path.relative_to(capsule).as_posix())
    return buf.getvalue()


def _upload(client: TestClient, capsule: Path) -> None:
    files = {"capsule": ("c.zip", _zip_of(capsule), "application/zip")}
    assert client.post("/v0/capsules", files=files).status_code == 201


def _staged(tmp_path: Path, note: str = "one") -> Path:
    path = tmp_path / "staged" / "capsule"
    path.parent.mkdir(parents=True, exist_ok=True)
    return sealed_capsule(path, {"logs/note.txt": note})


def _leftovers(home: Path) -> list[Path]:
    """Temporary copies still on disk after a request (the store's staging area)."""
    root = home / "capsules" / ".ingest-tmp"
    return [p for p in root.iterdir() if p.name.startswith("materialized-")] if root.exists() else []


def _run_id(capsule: Path) -> str:
    import yaml

    return str(yaml.safe_load((capsule / "capsule.yaml").read_text())["run_id"])


def _export(client: TestClient, run_id: str) -> Any:
    return client.post("/v0/evidence", json={"run_id": run_id})


def _members(answer: Any) -> dict[str, bytes]:
    assert answer.status_code == 202, answer.text
    with zipfile.ZipFile(Path(answer.json()["bundle_path"])) as zf:
        return {name: zf.read(name) for name in zf.namelist()}


#: The two members that carry the bundle's own id, time and signature.
_BUNDLE_OWN = ("manifest.json", "attestations/bundle.intoto.json", "signatures/bundle.sig")


def _comparable(members: dict[str, bytes]) -> dict[str, Any]:
    """Everything of a bundle that depends on the capsule, not on this export."""
    out: dict[str, Any] = {n: b for n, b in members.items() if n not in _BUNDLE_OWN}
    manifest = json.loads(members["manifest.json"])
    for volatile in ("bundle_id", "manifest_hash", "created_at"):
        manifest.pop(volatile)
    for key in ("artifacts", "attestations"):
        manifest[key] = [e for e in manifest[key] if e.get("path") not in _BUNDLE_OWN]
    manifest["signatures"] = [
        {k: v for k, v in e.items() if k != "signed_at"}  # the second of this export
        for e in manifest["signatures"]
        if e.get("envelope_path") not in _BUNDLE_OWN
    ]
    out["manifest.json"] = manifest
    return out


def _no_bundle_written() -> bool:
    folder = evidence._evidence_dir()
    return not evidence._BUNDLES and not (folder.exists() and list(folder.glob("*.zip")))


def _blob_keys(bucket: FakeS3) -> list[str]:
    return sorted(k for k in bucket.objects if "/blobs/" in k)


# ---------- evidence export ----------


def test_an_export_from_the_bucket_equals_the_filesystem_export(
    tmp_path: Path, bucket: FakeS3, home: Path
) -> None:
    staged = _staged(tmp_path)
    run_id = _run_id(staged)
    on_disk = _client(tmp_path, s3=False)
    _upload(on_disk, staged)
    baseline = _members(_export(on_disk, run_id))
    evidence._BUNDLES.clear()
    in_bucket = _client(tmp_path, s3=True)
    _upload(in_bucket, staged)

    answer = _export(in_bucket, run_id)

    assert _comparable(_members(answer)) == _comparable(baseline)
    assert "run-capsule/logs/note.txt" in _members(answer)
    assert _leftovers(home) == []


def test_an_export_contains_the_stored_capsule_file_for_file(
    tmp_path: Path, bucket: FakeS3, home: Path
) -> None:
    staged = _staged(tmp_path)
    client = _client(tmp_path, s3=True)
    _upload(client, staged)

    members = _members(_export(client, _run_id(staged)))

    exported = {n.removeprefix("run-capsule/"): b for n, b in members.items() if "run-capsule/" in n}
    assert exported == {k: v for k, v in tree(staged).items() if v is not None}


def test_an_export_of_an_unknown_run_is_a_404(tmp_path: Path, bucket: FakeS3, home: Path) -> None:
    client = _client(tmp_path, s3=True)

    answer = _export(client, "nothing")

    assert answer.status_code == 404, answer.text
    assert _no_bundle_written()


def test_a_capsule_is_copied_only_when_its_build_can_start(
    tmp_path: Path, bucket: FakeS3, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A copy holds a download slot, which reads of other capsules need."""
    lent: list[str] = []
    most: list[int] = []

    async def lend(store: Any, run_id: str, **_: Any) -> AbstractContextManager[Path]:
        @contextmanager
        def copy() -> Iterator[Path]:
            try:
                yield tmp_path
            finally:
                lent.remove(run_id)

        lent.append(run_id)
        most.append(len(lent))
        return copy()

    def build(body: Any, run_id: str, *_: Any) -> dict[str, str]:
        time.sleep(0.2)
        return {"run_id": run_id}

    monkeypatch.setattr(evidence, "lend_capsule", lend)
    monkeypatch.setattr(evidence, "_export_bundle", build)
    client = _client(tmp_path, s3=True)

    async def scenario() -> list[int]:
        transport = httpx.ASGITransport(app=client.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as http:
            posts = [http.post("/v0/evidence", json={"run_id": f"run-{n}"}) for n in range(6)]
            return [answer.status_code for answer in await asyncio.gather(*posts)]

    assert asyncio.run(scenario()) == [202] * 6
    assert len(most) == 6
    assert max(most) == 2
    assert lent == []


def test_an_export_reads_a_temporary_copy_and_never_the_local_directory(
    tmp_path: Path, bucket: FakeS3, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Rule G: the capsule lent by the store, owner-only, gone afterwards."""
    staged = _staged(tmp_path, "from the bucket")
    run_id = _run_id(staged)
    client = _client(tmp_path, s3=True)
    _upload(client, staged)
    decoy = home / "capsules" / run_id
    decoy.mkdir(parents=True)
    (decoy / "capsule.yaml").write_text(f"run_id: {run_id}\nstatus: decoy\n")
    seen: list[tuple[Path, int]] = []
    real = evidence._export_bundle

    def spy(body: dict[str, Any], run: str, capsule_path: Path, out_path: Path, auth: Any) -> Any:
        seen.append((capsule_path, stat.S_IMODE(capsule_path.parent.stat().st_mode)))
        return real(body, run, capsule_path, out_path, auth)

    monkeypatch.setattr(evidence, "_export_bundle", spy)

    members = _members(_export(client, run_id))

    assert members["run-capsule/logs/note.txt"] == b"from the bucket"
    assert b"decoy" not in members["run-capsule/capsule.yaml"]
    (lent, mode), = seen
    assert not lent.is_relative_to(home / "capsules" / run_id)
    assert lent.is_relative_to(home / "capsules" / ".ingest-tmp")
    assert mode == 0o700
    assert not lent.exists()
    assert _leftovers(home) == []


def test_a_failed_export_removes_the_temporary_copy(
    tmp_path: Path, bucket: FakeS3, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    staged = _staged(tmp_path)
    client = _client(tmp_path, s3=True)
    _upload(client, staged)

    def boom(self: object) -> Path:
        raise RuntimeError("the builder failed")

    monkeypatch.setattr("novafabric.evidence.bundle.EvidenceBundleBuilder.build", boom)

    answer = _export(client, _run_id(staged))

    assert answer.status_code == 500
    assert _leftovers(home) == []
    assert _no_bundle_written()


@pytest.mark.parametrize(
    "outage",
    [
        lambda _op, _key: ConnectionError("secret-endpoint.internal refused"),
        lambda _op, _key: FakeClientError("AccessDenied", 403),
    ],
    ids=["unreachable", "rejected-credentials"],
)
def test_a_store_that_does_not_answer_is_a_503_and_not_a_404(
    tmp_path: Path, bucket: FakeS3, home: Path, outage: Any
) -> None:
    """Rule B, for both routes; a local directory with the same run id is not used."""
    staged = _staged(tmp_path)
    run_id = _run_id(staged)
    client = _client(tmp_path, s3=True)
    _upload(client, staged)
    decoy = home / "capsules" / run_id
    decoy.mkdir(parents=True)
    (decoy / "capsule.yaml").write_text(f"run_id: {run_id}\nstatus: decoy\n")
    bucket.fail = outage

    for answer in (_export(client, run_id), client.post(f"/v0/seal/{run_id}/verify")):
        assert answer.status_code == 503, answer.text
        assert answer.json()["error"]["code"] == "capsule_store_unavailable"
        assert "secret-endpoint" not in answer.text
    assert _no_bundle_written()
    assert _leftovers(home) == []


@pytest.mark.parametrize("damage", ["changed", "missing"])
def test_a_capsule_that_fails_a_check_is_a_500_with_no_partial_content(
    tmp_path: Path, bucket: FakeS3, home: Path, damage: str
) -> None:
    """Rule C, for both routes: a changed or missing blob, never a bundle or a verdict."""
    staged = _staged(tmp_path)
    run_id = _run_id(staged)
    client = _client(tmp_path, s3=True)
    _upload(client, staged)
    victim = _blob_keys(bucket)[0]
    if damage == "changed":
        bucket.objects[victim] += b"tampered"
    else:
        del bucket.objects[victim]

    for answer in (_export(client, run_id), client.post(f"/v0/seal/{run_id}/verify")):
        assert answer.status_code == 500, answer.text
        assert answer.json()["error"]["code"] == "capsule_integrity_failed"
    assert _no_bundle_written()
    assert _leftovers(home) == []


# ---------- seal verification ----------

KEYS = Path(__file__).parent.parent / "fixtures" / "promote" / "keys"


@pytest.fixture
def promote_trust(monkeypatch: pytest.MonkeyPatch) -> None:
    """The fixture signers are self-signed: accept them, as the promote tests do."""
    monkeypatch.setenv("NOVAFABRIC_PROMOTE_INSECURE_SELF_SIGNED", "1")


def _approve(run_id: str, digest: str) -> None:
    """A proposal for *digest* and its approval, in the server's own stores."""
    from novafabric._paths import nova_home
    from novafabric.promote.bundle_store import PromoteBundleStore
    from novafabric.promote.policy_store import PolicyStore
    from novafabric.promote.predicates import (
        APPROVAL_PAYLOAD_TYPE,
        PROPOSAL_PAYLOAD_TYPE,
        build_approval_predicate,
        build_policy_predicate,
        build_proposal_predicate,
        sign_promote_envelope,
    )
    from novafabric.trust.novaseal.config import resolve_merkle_db_path

    policy = PolicyStore(resolve_merkle_db_path())
    bundles = PromoteBundleStore(nova_home())
    version = str(policy.put(json.dumps(build_policy_predicate(["proposer"], ["approver"]))))
    proposal = sign_promote_envelope(
        json.dumps(build_proposal_predicate(
            capsule_id=run_id, capsule_digest_hex=digest, target_env="staging",
            justification="Ready for production after the full review cycle.",
            proposer_subject="proposer", policy_version=version,
        )).encode(),
        PROPOSAL_PAYLOAD_TYPE, KEYS / "proposer.pem", KEYS / "proposer_cert.pem",
    )
    proposal_uuid = bundles.put_proposal(run_id, proposal)
    time.sleep(0.05)
    approval = sign_promote_envelope(
        json.dumps(build_approval_predicate(proposal, "approved", "approver")).encode(),
        APPROVAL_PAYLOAD_TYPE, KEYS / "approver.pem", KEYS / "approver_cert.pem",
    )
    bundles.put_approval(run_id, approval, proposal_uuid)
    policy.close()


def _digest(capsule: Path) -> str:
    from novafabric.promote.capsule_digest import capsule_content_digest

    return capsule_content_digest(capsule)


@pytest.mark.usefixtures("promote_trust")
def test_a_verdict_from_the_bucket_equals_the_filesystem_verdict(
    tmp_path: Path, bucket: FakeS3, home: Path
) -> None:
    staged = _staged(tmp_path)
    run_id = _run_id(staged)
    _approve(run_id, _digest(staged))
    on_disk = _client(tmp_path, s3=False)
    _upload(on_disk, staged)
    baseline = on_disk.post(f"/v0/seal/{run_id}/verify")
    in_bucket = _client(tmp_path, s3=True)
    _upload(in_bucket, staged)

    answer = in_bucket.post(f"/v0/seal/{run_id}/verify")

    assert baseline.status_code == answer.status_code == 200
    assert answer.json() == baseline.json()
    assert (answer.json()["passed"], answer.json()["content_checked"]) == (True, True)
    assert _leftovers(home) == []


@pytest.mark.usefixtures("promote_trust")
def test_a_verdict_for_an_unknown_run_equals_the_filesystem_verdict(
    tmp_path: Path, bucket: FakeS3, home: Path
) -> None:
    on_disk = _client(tmp_path, s3=False)
    in_bucket = _client(tmp_path, s3=True)

    baseline = on_disk.post("/v0/seal/nothing/verify").json()
    answer = in_bucket.post("/v0/seal/nothing/verify").json()

    assert (answer["passed"], answer["exit_code"]) == (False, 10)
    assert (answer["passed"], answer["exit_code"], answer["content_checked"]) == (
        baseline["passed"], baseline["exit_code"], baseline["content_checked"]
    )


@pytest.mark.usefixtures("promote_trust")
def test_a_verdict_binds_the_bucket_capsule_and_not_a_local_directory(
    tmp_path: Path, bucket: FakeS3, home: Path
) -> None:
    """Rule G: an approval of the local decoy's content does not verify the bucket's capsule."""
    staged = _staged(tmp_path)
    run_id = _run_id(staged)
    client = _client(tmp_path, s3=True)
    _upload(client, staged)
    decoy = home / "capsules" / run_id
    decoy.mkdir(parents=True)
    (decoy / "capsule.yaml").write_text(f"run_id: {run_id}\nstatus: decoy\n")
    _approve(run_id, _digest(decoy))

    answer = client.post(f"/v0/seal/{run_id}/verify").json()

    assert (answer["passed"], answer["exit_code"]) == (False, 10), answer
