"""Delayed, explicit MLflow publish of existing capsules: identifiers and hashes only."""

from __future__ import annotations

import json
import os
import re
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml

from novafabric.capture.finalize import seal_capsule
from novafabric.interop.mlflow_link import TAG_CAPSULE_DIGEST, MlflowLinkError, link_run
from novafabric.interop.mlflow_sync import publish_run
from novafabric.trust.novaseal.local_identity import init_local_identity

EXPERIMENT = "7"
CAPSULE_RUN_ID = "01HZY0000000000000000000AA"
GLOBAL_RUN_ID = "01HZY0000000000000000000GG"
SECRET = "SECRET-PROMPT-TEXT"


def _capsule(root: Path, name: str = "capsule", /, **fields: Any) -> Path:
    directory = root / name
    directory.mkdir()
    manifest = {"run_id": CAPSULE_RUN_ID, "status": "success", **fields}
    (directory / "capsule.yaml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    return directory


@pytest.fixture
def capsule(tmp_path: Path) -> Path:
    return _capsule(tmp_path)


class FakeClient:
    """The four ``MlflowClient`` methods, with MLflow's deleted-run visibility."""

    def __init__(self) -> None:
        self.runs: dict[str, SimpleNamespace] = {}
        self.creates: list[dict[str, Any]] = []
        self.terminated: list[tuple[str, str | None]] = []
        self.fail: set[str] = set()
        self.lose_create_response = False
        self.drop_tags = False

    def _check(self, method: str) -> None:
        if method in self.fail:
            raise RuntimeError(f"{method} refused at https://user:hunter2@host")

    def add(self, tags: dict[str, str], *, status: str, stage: str = "active") -> str:
        run_id = f"{len(self.runs):032x}"
        self.runs[run_id] = SimpleNamespace(
            data=SimpleNamespace(tags=dict(tags)),
            info=SimpleNamespace(run_id=run_id, status=status, lifecycle_stage=stage),
        )
        return run_id

    def search_runs(
        self,
        experiment_ids: list[str],
        filter_string: str = "",
        run_view_type: int = 1,
        max_results: int = 1000,
    ) -> list[SimpleNamespace]:
        self._check("search_runs")
        match = re.fullmatch(r"tags\.`([\w.]+)` = '([\w-]+)'", filter_string)
        assert match, filter_string
        key, value = match.groups()
        return [
            run
            for run in self.runs.values()
            if run.data.tags.get(key) == value
            and (run_view_type == 3 or run.info.lifecycle_stage == "active")
        ][:max_results]

    def create_run(
        self,
        experiment_id: str,
        start_time: int | None = None,
        tags: dict[str, Any] | None = None,
        run_name: str | None = None,
    ) -> SimpleNamespace:
        self._check("create_run")
        self.creates.append(
            {
                "experiment_id": experiment_id,
                "start_time": start_time,
                "tags": dict(tags or {}),
                "run_name": run_name,
            }
        )
        run_id = self.add({} if self.drop_tags else dict(tags or {}), status="RUNNING")
        if self.lose_create_response:
            raise TimeoutError("response lost")
        return self.runs[run_id]

    def get_run(self, run_id: str) -> SimpleNamespace:
        self._check("get_run")
        return self.runs[run_id]

    def set_terminated(self, run_id: str, status: str | None = None) -> None:
        self._check("set_terminated")
        self.terminated.append((run_id, status))
        self.runs[run_id].info.status = status


def _publish(capsule: Path, client: FakeClient, **kwargs: Any) -> Any:
    kwargs.setdefault("dry_run", False)
    return publish_run(capsule, experiment_id=EXPERIMENT, client=client, **kwargs)


def test_offline_preview_lists_the_tags_and_contacts_nothing(
    capsule: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MLFLOW_TRACKING_URI", "http://127.0.0.1:9")
    receipt = publish_run(capsule, experiment_id=EXPERIMENT)
    assert receipt.status == "local_only"
    assert receipt.mlflow_run_id is None
    assert receipt.tags == {
        "novafabric.sync.record_id": CAPSULE_RUN_ID,
        "novafabric.capsule.run_id": CAPSULE_RUN_ID,
        "novafabric.capsule.digest": receipt.capsule_digest,
    }
    assert [p.name for p in capsule.iterdir()] == ["capsule.yaml"]


def test_only_identifiers_and_the_digest_leave_the_machine(tmp_path: Path) -> None:
    capsule = _capsule(
        tmp_path,
        global_run_id=GLOBAL_RUN_ID,
        parent_run_id=GLOBAL_RUN_ID,
        rank=3,
        command=["python", "train.py", SECRET],
        error={"message": SECRET},
        alias="secret-alias",
        host={
            "hostname": "node-secret",
            "slurm": {
                "job_id": "4242",
                "array_job_id": "4240",
                "array_task_id": "2",
                "partition": "secret-partition",
                "cluster": "secret-cluster",
                "node_list_hash": "sha256:0123456789abcdef",
            },
        },
    )
    (capsule / "model-calls.jsonl").write_text(
        json.dumps({"prompt": SECRET, "response": SECRET}), encoding="utf-8"
    )
    (capsule / "env.lock").write_text(f"TOKEN={SECRET}\n", encoding="utf-8")
    client = FakeClient()

    receipt = _publish(capsule, client)

    assert receipt.status == "published"
    assert client.creates == [
        {
            "experiment_id": EXPERIMENT,
            "start_time": None,
            "run_name": CAPSULE_RUN_ID,
            "tags": {
                "novafabric.sync.record_id": CAPSULE_RUN_ID,
                "novafabric.capsule.run_id": CAPSULE_RUN_ID,
                "novafabric.capsule.digest": receipt.capsule_digest,
                "novafabric.capsule.global_run_id": GLOBAL_RUN_ID,
                "novafabric.capsule.parent_run_id": GLOBAL_RUN_ID,
                "novafabric.capsule.rank": "3",
                "novafabric.slurm.job_id": "4242",
                "novafabric.slurm.array_job_id": "4240",
                "novafabric.slurm.array_task_id": "2",
            },
        }
    ]
    assert receipt.tags == client.creates[0]["tags"]
    assert client.terminated == [(receipt.mlflow_run_id, "FINISHED")]


def test_values_that_are_not_identifiers_are_left_out(tmp_path: Path) -> None:
    capsule = _capsule(
        tmp_path,
        global_run_id="has spaces and /paths",
        parent_run_id=["list"],
        rank=True,
        host={"slurm": {"job_id": "12; rm -rf", "array_task_id": 4}},
    )
    receipt = publish_run(capsule, experiment_id=EXPERIMENT)
    assert set(receipt.tags) == {
        "novafabric.sync.record_id",
        "novafabric.capsule.run_id",
        "novafabric.capsule.digest",
    }


def test_attempts_of_a_requeued_job_are_told_apart(tmp_path: Path) -> None:
    tags = []
    for name, extra in (("first", {}), ("second", {"restart_count": 1})):
        capsule = _capsule(tmp_path, name, host={"slurm": {"job_id": "4242", **extra}})
        tags.append(publish_run(capsule, experiment_id=EXPERIMENT).tags)
    assert [t["novafabric.slurm.job_id"] for t in tags] == ["4242", "4242"]
    # No tag, not "0": the capsule of the first attempt does not say how often it restarted.
    assert [t.get("novafabric.slurm.restart_count") for t in tags] == [None, "1"]


@pytest.mark.parametrize("value", [True, -1, 1.0, "1", 10**9, None])
def test_a_restart_count_that_is_not_a_small_whole_number_is_left_out(
    tmp_path: Path, value: Any
) -> None:
    capsule = _capsule(tmp_path, host={"slurm": {"job_id": "4242", "restart_count": value}})
    tags = publish_run(capsule, experiment_id=EXPERIMENT).tags
    assert "novafabric.slurm.restart_count" not in tags


def test_dry_run_is_the_default_and_writes_nothing(capsule: Path) -> None:
    client = FakeClient()
    receipt = publish_run(capsule, experiment_id=EXPERIMENT, client=client)
    assert receipt.status == "dry_run"
    assert client.creates == [] and client.terminated == []


def test_publishing_again_creates_nothing(capsule: Path) -> None:
    client = FakeClient()
    first = _publish(capsule, client)
    again = _publish(capsule, client)
    assert (first.status, again.status) == ("published", "already_published")
    assert again.mlflow_run_id == first.mlflow_run_id
    assert len(client.creates) == 1 and len(client.terminated) == 1


def test_a_publisher_that_races_another_creates_nothing(capsule: Path) -> None:
    client = FakeClient()
    seen: list[str] = []
    search = client.search_runs

    def search_while_another_publishes(*args: Any, **kwargs: Any) -> Any:
        found = search(*args, **kwargs)
        client.search_runs = search  # type: ignore[method-assign]
        seen.append(_publish(capsule, client).status)
        return found

    client.search_runs = search_while_another_publishes  # type: ignore[method-assign]

    assert _publish(capsule, client).status == "published"
    assert seen == ["publish_in_progress"]
    assert len(client.creates) == 1
    # The lock is released afterwards, and the capsule itself is untouched.
    assert _publish(capsule, client).status == "already_published"
    assert [p.name for p in capsule.iterdir()] == ["capsule.yaml"]


def test_without_a_lock_nothing_is_published(capsule: Path) -> None:
    (capsule.parent / f".{CAPSULE_RUN_ID}.mlflow-publish.lock").mkdir()
    client = FakeClient()
    assert _publish(capsule, client).status == "lock_unavailable"
    assert client.creates == []
    assert _publish(capsule, client, dry_run=True).status == "dry_run"


def test_each_rank_gets_its_own_run(tmp_path: Path) -> None:
    client = FakeClient()
    for rank in (0, 1):
        capsule = _capsule(
            tmp_path,
            f"rank{rank}",
            run_id=f"01HZY0000000000000000000R{rank}",
            global_run_id=GLOBAL_RUN_ID,
            rank=rank,
            status="COMPLETE",
        )
        assert _publish(capsule, client).status == "published"
    assert [c["tags"]["novafabric.capsule.rank"] for c in client.creates] == ["0", "1"]


def test_two_capsules_of_the_same_rank_get_a_run_each(tmp_path: Path) -> None:
    """A rank that was started twice: neither capsule may hide the other or pass for it."""
    run_ids = ["01HZY0000000000000000000D0", "01HZY0000000000000000000D1"]
    first, second = (
        _capsule(
            tmp_path,
            run_id,
            run_id=run_id,
            global_run_id=GLOBAL_RUN_ID,
            parent_run_id=GLOBAL_RUN_ID,
            rank=1,
            status="COMPLETE",
            host={"slurm": {"job_id": "4242"}},
        )
        for run_id in run_ids
    )
    client = FakeClient()
    receipts: list[Any] = []
    search = client.search_runs

    def search_while_the_other_is_published(*args: Any, **kwargs: Any) -> Any:
        found = search(*args, **kwargs)
        client.search_runs = search  # type: ignore[method-assign]
        receipts.append(_publish(second, client))
        return found

    client.search_runs = search_while_the_other_is_published  # type: ignore[method-assign]
    receipts.insert(0, _publish(first, client))

    assert [r.status for r in receipts] == ["published", "published"]
    assert [r.capsule_run_id for r in receipts] == run_ids
    assert len(client.runs) == 2
    for capsule, receipt in zip((first, second), receipts, strict=True):
        tags = client.runs[receipt.mlflow_run_id].data.tags
        assert tags == receipt.tags
        assert tags["novafabric.capsule.run_id"] == receipt.capsule_run_id
        assert tags["novafabric.capsule.rank"] == "1"
        again = _publish(capsule, client)
        assert (again.status, again.mlflow_run_id, again.matching_runs) == (
            "already_published", receipt.mlflow_run_id, 1,
        )  # fmt: skip
    assert receipts[0].capsule_digest != receipts[1].capsule_digest
    assert len(client.creates) == 2


def test_same_run_id_with_other_content_is_a_conflict(tmp_path: Path) -> None:
    client = FakeClient()
    _publish(_capsule(tmp_path, "first"), client)
    other = _publish(_capsule(tmp_path, "second", status="failure"), client)
    assert other.status == "conflict"
    assert len(client.creates) == 1


def test_a_deleted_run_is_not_recreated(capsule: Path) -> None:
    client = FakeClient()
    first = _publish(capsule, client)
    client.runs[first.mlflow_run_id].info.lifecycle_stage = "deleted"
    assert _publish(capsule, client).status == "run_deleted"
    assert len(client.creates) == 1


def test_failed_lookup_creates_nothing_and_logs_no_credentials(
    capsule: Path, caplog: pytest.LogCaptureFixture
) -> None:
    client = FakeClient()
    client.fail.add("search_runs")
    assert _publish(capsule, client).status == "run_unavailable"
    assert client.creates == []
    assert "hunter2" not in caplog.text


def test_refused_create_is_reported(capsule: Path) -> None:
    client = FakeClient()
    client.fail.add("create_run")
    receipt = _publish(capsule, client)
    assert receipt.status == "write_failed" and receipt.mlflow_run_id is None


def test_lost_create_response_is_recovered_without_a_duplicate(capsule: Path) -> None:
    client = FakeClient()
    client.lose_create_response = True
    assert _publish(capsule, client).status == "write_failed"
    client.lose_create_response = False
    receipt = _publish(capsule, client)
    assert receipt.status == "already_published"
    assert len(client.creates) == 1
    assert client.terminated == [(receipt.mlflow_run_id, "FINISHED")]


def test_unterminated_record_is_finished_by_the_next_publish(capsule: Path) -> None:
    client = FakeClient()
    client.fail.add("set_terminated")
    first = _publish(capsule, client)
    assert first.status == "terminate_failed"
    assert _publish(capsule, client).status == "terminate_failed"
    client.fail.clear()
    # A dry run reports the record and leaves it as it is.
    assert _publish(capsule, client, dry_run=True).status == "already_published"
    assert client.terminated == []
    assert _publish(capsule, client).status == "already_published"
    assert client.terminated == [(first.mlflow_run_id, "FINISHED")]
    assert len(client.creates) == 1


def test_the_receipt_counts_the_runs_with_the_capsules_tags(capsule: Path) -> None:
    client = FakeClient()
    first = _publish(capsule, client)
    assert first.matching_runs is None  # created, not found
    assert _publish(capsule, client).matching_runs == 1
    tags = dict(client.runs[first.mlflow_run_id].data.tags)
    client.add(tags, status="FINISHED", stage="deleted")
    assert _publish(capsule, client).matching_runs == 1
    client.add(tags, status="FINISHED")
    again = _publish(capsule, client)
    assert (again.status, again.matching_runs) == ("already_published", 2)
    assert len(client.creates) == 1


def test_a_linked_run_that_publish_did_not_create_is_never_terminated(capsule: Path) -> None:
    client = FakeClient()
    run_id = client.add({}, status="RUNNING")
    tags = client.runs[run_id].data.tags
    tags["novafabric.capsule.run_id"] = CAPSULE_RUN_ID
    tags[TAG_CAPSULE_DIGEST] = link_run(capsule, run_id).capsule_digest
    receipt = _publish(capsule, client)
    assert receipt.status == "already_published" and receipt.mlflow_run_id == run_id
    assert client.creates == [] and client.terminated == []


@pytest.mark.parametrize(
    ("failure", "status"),
    [("get_run", "readback_failed"), ("drop_tags", "readback_mismatch")],
)
def test_unconfirmed_write_is_not_reported_as_published(
    capsule: Path, failure: str, status: str
) -> None:
    client = FakeClient()
    if failure == "drop_tags":
        client.drop_tags = True
    else:
        client.fail.add(failure)
    receipt = _publish(capsule, client)
    assert receipt.status == status
    assert receipt.mlflow_run_id is not None


def test_sealing_after_a_publish_is_a_conflict(
    capsule: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The digest covers ``.seal/``, so the published run stands for the unsealed capsule."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    init_local_identity(home)
    client = FakeClient()
    first = _publish(capsule, client)

    manifest = yaml.safe_load((capsule / "capsule.yaml").read_text(encoding="utf-8"))
    assert seal_capsule(capsule, manifest) is None
    after = _publish(capsule, client)

    assert (first.status, after.status) == ("published", "conflict")
    assert after.seal_status == "valid"
    assert after.capsule_digest != first.capsule_digest
    assert len(client.creates) == 1


@pytest.mark.parametrize(
    ("failure", "status"),
    [
        (None, "readback_mismatch"),
        ("set_terminated", "terminate_failed"),
        ("get_run", "readback_failed"),
        ("lost_response", "write_failed"),
    ],
)
def test_publishing_again_after_the_server_lost_the_tags_makes_a_second_run(
    capsule: Path, failure: str | None, status: str
) -> None:
    """The tags are the only way back to a run, whatever the first call answered."""
    client = FakeClient()
    client.drop_tags = True
    client.lose_create_response = failure == "lost_response"
    client.fail |= {failure} if failure in ("set_terminated", "get_run") else set()
    first = _publish(capsule, client)

    client.lose_create_response = False
    client.fail.clear()
    again = _publish(capsule, client)

    assert (first.status, again.status) == (status, "readback_mismatch")
    assert len(client.runs) == 2


@pytest.mark.parametrize("status", ["RUNNING", None, "something-else"])
def test_a_capsule_that_is_not_final_is_refused(tmp_path: Path, status: str | None) -> None:
    client = FakeClient()
    with pytest.raises(MlflowLinkError, match="not finished"):
        _publish(_capsule(tmp_path, status=status), client)
    assert client.creates == []


def test_a_capsule_with_a_broken_seal_is_refused(capsule: Path) -> None:
    (capsule / ".seal").mkdir()
    (capsule / ".seal" / "manifest.dsse").write_text("not an envelope", encoding="utf-8")
    client = FakeClient()
    with pytest.raises(MlflowLinkError):
        _publish(capsule, client)
    assert client.creates == []


QUIET = ("MLFLOW_SUPPRESS_PRINTING_URL_TO_STDOUT", "MLFLOW_DISABLE_TELEMETRY")


class SettingsClient(FakeClient):
    """Records what MLflow would read from the environment in each writing call."""

    def __init__(self) -> None:
        super().__init__()
        self.held: dict[str, list[str | None]] = {}

    def _check(self, method: str) -> None:
        self.held[method] = [os.environ.get(key) for key in QUIET]
        super()._check(method)


@pytest.mark.parametrize("before", [None, "false"])
@pytest.mark.parametrize("fails", [None, "create_run", "set_terminated"])
def test_mlflow_neither_prints_its_address_nor_reports_usage(
    capsule: Path, monkeypatch: pytest.MonkeyPatch, before: str | None, fails: str | None
) -> None:
    # MLflow prints the tracking URI, with its login, when a run ends, and creating one
    # sends usage data to the MLflow project. The caller's own settings come back.
    for key in QUIET:
        monkeypatch.delenv(key, raising=False)
        if before is not None:
            monkeypatch.setenv(key, before)
    client = SettingsClient()
    client.fail |= {fails} if fails else set()

    _publish(capsule, client)

    writes = {"create_run"} if fails == "create_run" else {"create_run", "set_terminated"}
    assert writes <= set(client.held)
    assert all(held == ["true", "true"] for held in client.held.values())
    assert [os.environ.get(key) for key in QUIET] == [before, before]


def test_the_settings_come_back_after_publishers_in_two_threads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for key in QUIET:
        monkeypatch.delenv(key, raising=False)
    both_inside = threading.Barrier(2)
    first_done = threading.Event()

    class Overlapping(SettingsClient):
        def create_run(self, *args: Any, **kwargs: Any) -> SimpleNamespace:
            both_inside.wait(timeout=30)
            if self is second:
                first_done.wait(timeout=30)
            return super().create_run(*args, **kwargs)

    first, second = Overlapping(), Overlapping()
    capsules = []
    for name in ("one", "two"):
        (tmp_path / name).mkdir()
        capsules.append(_capsule(tmp_path / name))

    def publish_first() -> None:
        _publish(capsules[0], first)
        first_done.set()

    thread = threading.Thread(target=publish_first)
    thread.start()
    _publish(capsules[1], second)
    thread.join(timeout=30)

    assert second.held["create_run"] == ["true", "true"]
    assert [os.environ.get(key) for key in QUIET] == [None, None]


def test_bad_inputs_are_refused(capsule: Path) -> None:
    with pytest.raises(MlflowLinkError):
        publish_run(capsule, experiment_id="1' OR '1")
    with pytest.raises(MlflowLinkError):
        publish_run(capsule, experiment_id=EXPERIMENT, dry_run=False)


def test_roundtrip_against_a_real_local_mlflow(capsule: Path, tmp_path: Path) -> None:
    tracking = pytest.importorskip("mlflow.tracking")
    uri = f"sqlite:///{tmp_path / 'mlflow.db'}"
    client = tracking.MlflowClient(tracking_uri=uri)
    experiment = client.create_experiment("sync", artifact_location=str(tmp_path / "art"))

    first = publish_run(capsule, experiment_id=experiment, tracking_uri=uri, dry_run=False)
    again = publish_run(capsule, experiment_id=experiment, tracking_uri=uri, dry_run=False)

    assert (first.status, again.status) == ("published", "already_published")
    assert client.get_run(first.mlflow_run_id).info.status == "FINISHED"
