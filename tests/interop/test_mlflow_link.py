"""Opt-in MLflow run back-link: offline link, dry run, publish, negative cases."""

from __future__ import annotations

import sys
import threading
import traceback
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml

from novafabric.interop.mlflow_link import (
    TAG_ALLOWLIST,
    TAG_CAPSULE_DIGEST,
    TAG_CAPSULE_RUN_ID,
    MlflowLinkError,
    check_link,
    link_run,
    read_receipt,
    write_receipt,
)

RUN = "a" * 32
CAPSULE_RUN_ID = "01HZY0000000000000000000AA"


@pytest.fixture
def capsule(tmp_path: Path) -> Path:
    directory = tmp_path / "capsule"
    directory.mkdir()
    (directory / "capsule.yaml").write_text(
        yaml.safe_dump({"run_id": CAPSULE_RUN_ID, "status": "success"}), encoding="utf-8"
    )
    return directory


class FakeClient:
    def __init__(
        self,
        *,
        tags: dict[str, str] | None = None,
        status: str = "FINISHED",
        stage: str = "active",
        deny_write: bool = False,
        drop_write: bool = False,
        missing: bool = False,
    ) -> None:
        self.tags = dict(tags or {})
        self.status, self.stage = status, stage
        self.deny_write, self.drop_write, self.missing = deny_write, drop_write, missing
        self.writes: list[tuple[str, str]] = []

    def get_run(self, run_id: str) -> Any:
        if self.missing:
            raise RuntimeError("no such run at https://user:secret@host")
        return SimpleNamespace(
            data=SimpleNamespace(tags=dict(self.tags)),
            info=SimpleNamespace(status=self.status, lifecycle_stage=self.stage),
        )

    def set_tag(self, run_id: str, key: str, value: Any) -> None:
        if self.deny_write:
            raise PermissionError("denied")
        self.writes.append((key, value))
        if not self.drop_write:
            self.tags[key] = value


def test_offline_link_needs_no_client_and_does_not_touch_capsule(
    capsule: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MLFLOW_TRACKING_URI", "http://127.0.0.1:9")
    receipt = link_run(capsule, RUN)
    assert receipt.status == "local_only"
    assert receipt.seal_status == "absent"
    assert receipt.capsule_run_id == CAPSULE_RUN_ID
    assert receipt.capsule_digest.startswith("sha256:")
    assert [p.name for p in capsule.iterdir()] == ["capsule.yaml"]


def test_dry_run_is_the_default_and_writes_nothing(capsule: Path) -> None:
    client = FakeClient()
    assert link_run(capsule, RUN, client=client).status == "dry_run"
    assert client.writes == []


def test_publish_finished_run_writes_only_allowlisted_tags(capsule: Path) -> None:
    client = FakeClient(status="FINISHED")
    receipt = link_run(capsule, RUN, client=client, dry_run=False)
    assert receipt.status == "published"
    assert receipt.mlflow_run_status == "FINISHED"
    assert tuple(key for key, _ in client.writes) == TAG_ALLOWLIST
    assert client.tags[TAG_CAPSULE_DIGEST] == receipt.capsule_digest
    again = link_run(capsule, RUN, client=client, dry_run=False)
    assert again.status == "already_linked"
    assert len(client.writes) == len(TAG_ALLOWLIST)


@pytest.mark.parametrize(
    ("options", "status"),
    [
        ({"deny_write": True}, "write_failed"),
        ({"drop_write": True}, "readback_mismatch"),
        ({"stage": "deleted"}, "run_deleted"),
        ({"missing": True}, "run_unavailable"),
        ({"tags": {TAG_CAPSULE_DIGEST: "sha256:other"}}, "conflict"),
    ],
)
def test_remote_failures_are_reported(
    capsule: Path, options: dict[str, Any], status: str
) -> None:
    client = FakeClient(**options)
    receipt = link_run(capsule, RUN, client=client, dry_run=False)
    assert receipt.status == status
    assert client.writes == [] or options == {"drop_write": True}


def test_changed_tag_does_not_replace_the_receipt(capsule: Path, tmp_path: Path) -> None:
    client = FakeClient()
    receipt = link_run(capsule, RUN, client=client, dry_run=False)
    path = write_receipt(receipt, tmp_path / "link.json", capsule_dir=capsule)
    client.tags[TAG_CAPSULE_DIGEST] = "sha256:forged"

    check = check_link(read_receipt(path), capsule, client=client)
    assert check.capsule_matches and check.tag_state == "differs"
    with pytest.raises(MlflowLinkError):
        write_receipt(receipt, path, capsule_dir=capsule)
    assert read_receipt(path) == receipt


def test_check_reports_missing_tags_and_edited_capsule(capsule: Path) -> None:
    receipt = link_run(capsule, RUN)
    assert check_link(receipt, capsule).tag_state == "not_checked"
    assert check_link(receipt, capsule, client=FakeClient()).tag_state == "missing"
    (capsule / "extra.txt").write_text("changed", encoding="utf-8")
    assert not check_link(receipt, capsule).capsule_matches


def test_annotations_do_not_change_the_digest(capsule: Path) -> None:
    before = link_run(capsule, RUN).capsule_digest
    (capsule / "scores.jsonl").write_text("{}\n", encoding="utf-8")
    assert link_run(capsule, RUN).capsule_digest == before


def test_receipt_inside_capsule_is_refused(capsule: Path) -> None:
    with pytest.raises(MlflowLinkError):
        write_receipt(link_run(capsule, RUN), capsule / "link.json", capsule_dir=capsule)


def test_source_drops_credentials_and_paths(capsule: Path) -> None:
    remote = link_run(
        capsule, RUN, tracking_uri="https://u:pw@host:5000/x?t=1", client=FakeClient()
    )
    assert remote.mlflow_source == "https://host:5000/…"
    local = link_run(capsule, RUN, tracking_uri="sqlite:////home/me/m.db", client=FakeClient())
    assert local.mlflow_source == "sqlite:"


def test_bad_inputs_are_refused(capsule: Path, tmp_path: Path) -> None:
    with pytest.raises(MlflowLinkError):
        link_run(capsule, "../../etc")
    with pytest.raises(MlflowLinkError):
        link_run(tmp_path / "absent", RUN)
    with pytest.raises(MlflowLinkError):
        link_run(capsule, RUN, dry_run=False)
    with pytest.raises(MlflowLinkError):
        read_receipt(tmp_path / "absent.json")


@pytest.mark.parametrize("fails", [True, False])
def test_a_client_that_cannot_be_built_is_a_link_error(
    capsule: Path, monkeypatch: pytest.MonkeyPatch, fails: bool
) -> None:
    # MLflow checks the URI while building the client, e.g. "localhost:5000" without "http://".
    uri = "user:" + "hunter2" + "@localhost:5000"
    fake = FakeClient()

    def build(tracking_uri: str) -> FakeClient:
        if fails:
            raise ValueError(f"unsupported URI {tracking_uri!r}")
        return fake

    monkeypatch.setitem(sys.modules, "mlflow.tracking", SimpleNamespace(MlflowClient=build))
    if not fails:
        assert link_run(capsule, RUN, tracking_uri=uri).status == "dry_run"
        return
    with pytest.raises(MlflowLinkError, match="ValueError") as caught:
        link_run(capsule, RUN, tracking_uri=uri)
    assert "hunter2" not in "".join(traceback.format_exception(caught.value))


def test_roundtrip_against_a_real_local_mlflow(capsule: Path, tmp_path: Path) -> None:
    tracking = pytest.importorskip("mlflow.tracking")
    uri = f"sqlite:///{tmp_path / 'mlflow.db'}"
    client = tracking.MlflowClient(tracking_uri=uri)
    experiment = client.create_experiment("link", artifact_location=str(tmp_path / "art"))
    run_id = client.create_run(experiment).info.run_id
    client.set_terminated(run_id)

    receipt = link_run(capsule, run_id, tracking_uri=uri, dry_run=False)

    assert receipt.status == "published"
    tags = client.get_run(run_id).data.tags
    assert tags[TAG_CAPSULE_DIGEST] == receipt.capsule_digest
    assert tags[TAG_CAPSULE_RUN_ID] == CAPSULE_RUN_ID


class RacingClient(FakeClient):
    """Runs a second link after the first has read the tags and before it writes one."""

    def __init__(self, rival: Path) -> None:
        super().__init__()
        self.rival = rival
        self.rival_status: str | None = None
        self.raced = False

    def set_tag(self, run_id: str, key: str, value: Any) -> None:
        if not self.raced:
            self.raced = True
            other = threading.Thread(target=self._link_rival, args=(run_id,))
            other.start()
            other.join(timeout=30)
        super().set_tag(run_id, key, value)

    def _link_rival(self, run_id: str) -> None:
        self.rival_status = link_run(self.rival, run_id, client=self, dry_run=False).status


@pytest.mark.parametrize("same_capsule", [False, True])
def test_concurrent_link_does_not_overwrite(
    capsule: Path, tmp_path: Path, same_capsule: bool
) -> None:
    rival = capsule
    if not same_capsule:
        rival = tmp_path / "rival"
        rival.mkdir()
        (rival / "capsule.yaml").write_text(
            yaml.safe_dump({"run_id": "01HZY0000000000000000000BB", "status": "success"}),
            encoding="utf-8",
        )
    client = RacingClient(rival)

    first = link_run(capsule, RUN, client=client, dry_run=False)

    assert (first.status, client.rival_status) == ("published", "link_in_progress")
    assert tuple(key for key, _ in client.writes) == TAG_ALLOWLIST
    assert check_link(first, capsule, client=client).tag_state == "matches"
    after = link_run(rival, RUN, client=client, dry_run=False)
    assert after.status == ("already_linked" if same_capsule else "conflict")


def test_without_a_lock_no_tag_is_written(capsule: Path) -> None:
    (capsule.parent / f".{RUN}.mlflow-link.lock").mkdir()
    client = FakeClient()
    assert link_run(capsule, RUN, client=client, dry_run=False).status == "lock_unavailable"
    assert client.writes == []
    assert link_run(capsule, RUN, client=client).status == "dry_run"


def test_a_platform_without_fcntl_writes_unlocked(
    capsule: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("novafabric.interop.mlflow_link.fcntl", None)
    client = FakeClient()
    assert link_run(capsule, RUN, client=client, dry_run=False).status == "published"
    assert not (capsule.parent / f".{RUN}.mlflow-link.lock").exists()
