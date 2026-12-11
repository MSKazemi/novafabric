"""Opt-in MLflow run back-link: offline link, dry run, publish, negative cases."""

from __future__ import annotations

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
