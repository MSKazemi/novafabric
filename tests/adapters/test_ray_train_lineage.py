"""Dataset and model references, restored checkpoints and signed bundles of a Train run.

A stand-in for ``ray.train`` except where a test says it uses a real one.
"""
from __future__ import annotations

import json
import shutil
import sys
import zipfile
from collections.abc import Callable
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest
import yaml
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from typer.testing import CliRunner

from novafabric.adapters.ray_train import (
    EXTENSION_KEY,
    capture_train_worker,
    record_checkpoint,
    record_dataset,
    record_model,
    record_restored_checkpoint,
    record_tune_trial,
)
from novafabric.cli.main import app
from novafabric.evidence.ray_train_workers import RayTrainRunReport, aggregate_train_workers
from novafabric.trust.novaseal.local_identity import init_local_identity

RAW = b"row-7,alice@example.com,raw-dataset-canary\n"


@pytest.fixture
def worker(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Callable[..., Path]:
    """Run one captured worker of a two-worker run; the capsule it wrote."""
    store = tmp_path / "store"

    def run(rank: int, body: Callable[[], object] = lambda: None) -> Path:
        module = ModuleType("ray.train")
        module.get_context = lambda: SimpleNamespace(  # type: ignore[attr-defined]
            get_world_rank=lambda: rank, get_world_size=lambda: 2,
            get_experiment_name=lambda: "exp",
        )
        monkeypatch.setitem(sys.modules, "ray", ModuleType("ray"))
        monkeypatch.setitem(sys.modules, "ray.train", module)
        before = set(store.glob("*"))
        try:
            capture_train_worker("train", data_dir=store)(lambda: body())()
        except RuntimeError:
            pass
        (made,) = set(store.glob("*")) - before
        return made

    return run


def _facet(capsule: Path) -> dict[str, Any]:
    facet: dict[str, Any] = yaml.safe_load((capsule / "capsule.yaml").read_text())["extensions"][
        EXTENSION_KEY
    ]
    return facet


def _report(tmp_path: Path) -> RayTrainRunReport:
    dirs = [p for p in (tmp_path / "store").iterdir() if p.is_dir()]
    return aggregate_train_workers(dirs, expected_workers=2)


def _files(folder: Path, data: bytes) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "part.bin").write_bytes(data)
    return folder


def _dies() -> None:
    raise RuntimeError("boom")


# ── dataset and model references ─────────────────────────────────────────


def test_dataset_and_model_are_linked_by_digest_without_their_bytes(
    worker: Callable[..., Path], tmp_path: Path
) -> None:
    data, weights = _files(tmp_path / "data", RAW), _files(tmp_path / "model", b"weights-canary")

    def body() -> None:
        record_dataset(data, ref="s3://user:pw@bucket/sales?token=t", revision="2026-12-01")
        record_model(weights, ref="models:/base/3")

    first, second = worker(0, body), worker(1, body)

    (dataset,) = _facet(first)["datasets"]
    assert dataset["ref"] == "s3://bucket/sales" and dataset["revision"] == "2026-12-01"
    assert dataset["digest_source"] == "verified"
    # The same files give the same digest again: the link can be checked later.
    assert _facet(second)["datasets"] == [dataset]
    for capsule in (first, second):
        held = b"".join(p.read_bytes() for p in capsule.rglob("*") if p.is_file())
        assert RAW.strip() not in held and b"weights-canary" not in held
    report = _report(tmp_path)
    assert [(r.kind, r.ref, r.run_ids) for r in report.references] == [
        ("dataset", "s3://bucket/sales", sorted([first.name, second.name])),
        ("model", "models:/base/3", sorted([first.name, second.name])),
    ]
    assert report.reference_conflicts == []


@pytest.mark.parametrize("differs", ["bytes", "revision"])
def test_workers_that_saw_another_dataset_under_one_name_are_named(
    worker: Callable[..., Path], tmp_path: Path, differs: str
) -> None:
    one, two = _files(tmp_path / "one", b"1"), _files(tmp_path / "two", b"2")

    def read(path: Path, revision: str) -> Callable[[], None]:
        def body() -> None:
            record_dataset(path, ref="s3://b/sales", revision=revision)

        return body

    worker(0, read(one, "r1"))
    worker(1, read(two, "r1") if differs == "bytes" else read(one, "r2"))

    report = _report(tmp_path)

    assert report.reference_conflicts == ["dataset s3://b/sales"]
    assert len(report.references) == 2


def test_a_digest_that_was_not_computed_is_self_reported(
    worker: Callable[..., Path], tmp_path: Path
) -> None:
    claimed = "sha256:" + "a" * 64
    capsule = worker(0, lambda: record_dataset(ref="s3://b/big", digest=claimed))
    worker(1)

    (entry,) = _facet(capsule)["datasets"]

    assert (entry["digest"], entry["digest_source"]) == (claimed, "self_reported")


def test_nothing_is_recorded_outside_a_worker(tmp_path: Path) -> None:
    assert record_dataset(ref="s3://b/x") is None
    assert record_model(ref="models:/x/1") is None
    assert record_restored_checkpoint(ref="s3://b/c") is None


def test_the_facet_of_a_worker_that_records_no_reference_is_unchanged(
    worker: Callable[..., Path],
) -> None:
    assert sorted(_facet(worker(0))) == ["checkpoints", "worker"]


@pytest.mark.parametrize(
    ("arguments", "marker"),
    [
        ({"revision": 3}, "revision_rejected"),
        ({"ref": 3}, "ref_rejected"),
        ({"path": 3}, "not_verified_reason"),
        ({"path": "a\0b"}, "not_verified_reason"),
    ],
)
def test_one_argument_of_the_wrong_type_keeps_the_rest_of_the_entry(
    worker: Callable[..., Path], arguments: dict[str, Any], marker: str
) -> None:
    claimed = "sha256:" + "a" * 64
    given = {"ref": "s3://b/sales", "revision": "r1", "digest": claimed, **arguments}
    path = given.pop("path", None)

    (entry,) = _facet(worker(0, lambda: record_dataset(path, **given)))["datasets"]

    assert (entry["digest"], entry["digest_source"]) == (claimed, "self_reported")
    assert marker in entry
    for name in ("ref", "revision"):
        if name not in arguments:
            assert entry[name] == given[name]


@pytest.mark.parametrize(
    ("given", "kept"),
    [
        ("acct:models?sig=s3cr3t", "acct:models"),
        ("models:/base/3?token=s3cr3t", "models:/base/3"),
        ("bucket/key?X-Amz-Signature=s3cr3t", "bucket/key"),
        ("https://host/x#access_token=s3cr3t", "https://host/x"),
        ("https://user:s3cr3t@host/repo?token=s3cr3t", "https://host/repo"),
        ("user:s3cr3t@host/repo", "user:host/repo"),
        ("hf:user:s3cr3t@host/repo", "hf:host/repo"),
        # A password that was not percent-encoded: nothing of it can be told from a path.
        ("https://user:s3cr3t/more@host/repo", None),
        ("https://user:s3cr3t?more@host/repo", None),
        # Names that only look like it are kept as they are.
        ("2026-12-01", "2026-12-01"),
        ("sales#2", "sales#2"),
        ("org/model@9f3c1e2", "org/model@9f3c1e2"),
        ("models:/base@champion", "models:/base@champion"),
        ("repo:latest@sha256:" + "0" * 64, "repo:latest@sha256:" + "0" * 64),
        ("docker://image:latest", "docker://image:latest"),
        ("C:\\data\\sales", "C:\\data\\sales"),
    ],
)
def test_a_credential_in_a_ref_or_revision_is_not_recorded(
    worker: Callable[..., Path], given: str, kept: str | None
) -> None:
    capsule = worker(0, lambda: record_dataset(ref=given, revision=given))

    (entry,) = _facet(capsule)["datasets"]

    assert (entry.get("ref"), entry.get("revision")) == (kept, kept)
    assert ("ref_rejected" in entry, "revision_rejected" in entry) == (kept is None,) * 2
    assert b"s3cr3t" not in b"".join(p.read_bytes() for p in capsule.rglob("*") if p.is_file())


# ── attempts linked by the checkpoint they restored ──────────────────────


def test_a_restart_is_linked_to_the_attempt_whose_checkpoint_it_restored(
    worker: Callable[..., Path], tmp_path: Path
) -> None:
    saved = _files(tmp_path / "ckpt", b"step-1")

    def fails_after_saving() -> None:
        record_checkpoint(saved)
        _dies()

    failed = worker(0, fails_after_saving)
    restored = tmp_path / "restored"
    shutil.copytree(saved, restored)  # Ray hands the restarted worker a copy
    again = worker(0, lambda: record_restored_checkpoint(restored))
    worker(1)

    report = _report(tmp_path)

    (link,) = report.restored_from
    assert (link.run_id, link.from_run_id, link.digest_source) == (
        again.name, failed.name, "verified"
    )
    assert report.unlinked_restores == []
    assert report.completeness == "partial"  # the failed attempt stays in the run


def test_a_restore_that_no_given_capsule_saved_is_partial_lineage(
    worker: Callable[..., Path], tmp_path: Path
) -> None:
    lost = _files(tmp_path / "ckpt", b"from-a-killed-worker")
    again = worker(0, lambda: record_restored_checkpoint(lost))
    worker(1, lambda: record_restored_checkpoint(ref="s3://b/unreadable"))

    report = _report(tmp_path)

    assert report.restored_from == []
    assert sorted(report.unlinked_restores) == sorted(
        [again.name, *(w.run_id for w in report.workers if w.world_rank == 1)]
    )


def test_a_worker_that_reloads_what_it_saved_itself_links_to_nothing(
    worker: Callable[..., Path], tmp_path: Path
) -> None:
    saved = _files(tmp_path / "ckpt", b"best")

    def body() -> None:
        record_checkpoint(saved)
        record_restored_checkpoint(saved)

    worker(0, body)
    worker(1)

    report = _report(tmp_path)

    assert (report.restored_from, report.unlinked_restores) == ([], [])


@pytest.mark.parametrize("other_restores", [False, True])
def test_saving_a_restored_checkpoint_again_does_not_hide_a_lost_origin(
    worker: Callable[..., Path], tmp_path: Path, other_restores: bool
) -> None:
    lost = _files(tmp_path / "ckpt", b"from-an-attempt-with-no-capsule")

    def restores_and_saves_again() -> None:
        record_restored_checkpoint(lost)
        record_checkpoint(lost)

    first = worker(0, restores_and_saves_again)
    # A worker of the same attempt resumed from that attempt too, not from the one that re-saved.
    second = worker(1, (lambda: record_restored_checkpoint(lost)) if other_restores
                    else lambda: None)

    report = _report(tmp_path)

    assert report.restored_from == []
    assert report.unlinked_restores == sorted(
        [first.name, second.name] if other_restores else [first.name]
    )


def test_a_checkpoint_saved_again_after_a_restore_keeps_its_first_origin(
    worker: Callable[..., Path], tmp_path: Path
) -> None:
    saved = _files(tmp_path / "ckpt", b"step-1")

    def saves_and_dies() -> None:
        record_checkpoint(saved)
        _dies()

    def resumes_saves_and_dies() -> None:
        record_restored_checkpoint(saved)
        record_checkpoint(saved)
        _dies()

    origin = worker(0, saves_and_dies)
    middle = worker(0, resumes_saves_and_dies)
    last = worker(0, lambda: record_restored_checkpoint(saved))
    worker(1)

    report = _report(tmp_path)

    assert sorted((r.run_id, r.from_run_id) for r in report.restored_from) == sorted(
        [(middle.name, origin.name), (last.name, origin.name)]
    )
    assert report.unlinked_restores == []


def test_a_link_made_of_a_claimed_digest_says_so(
    worker: Callable[..., Path], tmp_path: Path
) -> None:
    saved = _files(tmp_path / "ckpt", b"step-1")

    def save() -> None:
        record_checkpoint(saved)

    worker(0, save)
    digest = _facet(next((tmp_path / "store").glob("*")))["checkpoints"][0]["digest"]
    worker(1, lambda: record_restored_checkpoint(digest=digest))

    (link,) = _report(tmp_path).restored_from

    assert link.digest_source == "self_reported"


def test_entries_over_the_limit_are_reported_as_dropped(
    worker: Callable[..., Path], tmp_path: Path
) -> None:
    def body() -> None:
        for number in range(101):
            record_restored_checkpoint(digest=f"sha256:{number:064x}")
        for number in range(102):
            record_dataset(ref=f"s3://b/shard-{number}")
        for number in range(103):
            record_checkpoint(ref=f"s3://b/step-{number}")

    first = worker(0, body)
    worker(1, lambda: record_model(ref="models:/base/3"))

    report = _report(tmp_path)

    assert [(d.run_id, d.kind, d.count) for d in report.dropped_entries] == [
        (first.name, "checkpoint", 3),
        (first.name, "dataset", 2),
        (first.name, "restored_checkpoint", 1),
    ]


# ── a signed bundle of the run ───────────────────────────────────────────


def _bundle(
    tmp_path: Path, capsules: list[Path], lost: tuple[str, ...] = ()
) -> tuple[Path, Any]:
    key = tmp_path / "bundle.pem"
    key.write_bytes(
        Ed25519PrivateKey.generate().private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    population = tmp_path / "population.txt"
    population.write_text("".join(f"{name}\n" for name in (*(c.name for c in capsules), *lost)))
    out = tmp_path / "run.zip"
    done = CliRunner().invoke(app, [
        "evidence", "export-selection", *map(str, capsules), "--population", str(population),
        "--key", str(key), "--require-seal", "--output", str(out),
    ])
    return out, done


def test_a_sealed_run_goes_into_one_signed_bundle_that_verifies(
    worker: Callable[..., Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    init_local_identity(home)
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    capsules = [worker(0), worker(1)]

    out, done = _bundle(tmp_path, capsules)

    assert done.exit_code == 0, done.output
    checked = CliRunner().invoke(app, ["verify", str(out)])
    assert checked.exit_code == 0, checked.output
    with zipfile.ZipFile(out) as bundle:
        selection = json.loads(bundle.read("selection.json"))
    assert all(c.name in json.dumps(selection) for c in capsules)


def test_an_execution_that_left_no_capsule_makes_the_bundle_a_partial_hand_over(
    worker: Callable[..., Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    init_local_identity(home)
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    killed = "01MB0000000000000000000000"

    out, done = _bundle(tmp_path, [worker(0)], lost=(killed,))
    checked = CliRunner().invoke(app, ["verify", str(out)])

    assert done.exit_code == 0 and checked.exit_code == 0, done.output + checked.output
    assert "PARTIAL hand-over" in checked.output and killed in checked.output


def test_without_a_signing_profile_a_sealed_bundle_is_refused(
    worker: Callable[..., Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "unconfigured"))
    capsules = [worker(0), worker(1)]

    out, done = _bundle(tmp_path, capsules)

    assert done.exit_code == 2, done.output
    assert not out.exists()


# ── Ray Tune trials ──────────────────────────────────────────────────────


def test_the_trial_the_caller_names_is_recorded_as_self_reported(
    worker: Callable[..., Path], tmp_path: Path
) -> None:
    def body() -> None:
        record_tune_trial("a1b2_00000")

    first, _ = worker(0, body), worker(1, body)

    assert _facet(first)["tune_trial"] == {"trial_id": "a1b2_00000", "source": "self_reported"}
    report = _report(tmp_path)
    assert report.tune_trial_ids == ["a1b2_00000"]
    assert report.completeness == "complete", report


def test_workers_of_two_trials_are_not_one_run(
    worker: Callable[..., Path], tmp_path: Path
) -> None:
    worker(0, lambda: record_tune_trial("a1b2_00000"))
    worker(1, lambda: record_tune_trial("a1b2_00001"))

    report = _report(tmp_path)

    assert report.tune_trial_ids == ["a1b2_00000", "a1b2_00001"]
    assert report.completeness == "partial"


def test_a_worker_that_named_no_trial_disagrees_with_nothing(
    worker: Callable[..., Path], tmp_path: Path
) -> None:
    worker(0, lambda: record_tune_trial("a1b2_00000"))
    worker(1)

    report = _report(tmp_path)

    assert report.tune_trial_ids == ["a1b2_00000"]
    assert report.completeness == "complete", report


@pytest.mark.parametrize(
    ("given", "recorded"),
    [
        (7, {"trial_id_rejected": "not text"}),
        (None, {"trial_id_rejected": "not text"}),
        ("", {"trial_id_rejected": "empty"}),
        ("t?token=s3cr3t", {"trial_id": "t", "source": "self_reported"}),
    ],
)
def test_a_trial_id_that_is_not_usable_is_not_kept(
    worker: Callable[..., Path], tmp_path: Path, given: Any, recorded: dict[str, str]
) -> None:
    capsule = worker(0, lambda: record_tune_trial(given))

    assert _facet(capsule)["tune_trial"] == recorded
    assert b"s3cr3t" not in (capsule / "capsule.yaml").read_bytes()
    assert _report(tmp_path).tune_trial_ids == ([recorded["trial_id"]] if "source" in recorded else [])


def test_outside_a_captured_worker_no_trial_is_recorded() -> None:
    assert record_tune_trial("a1b2_00000") is None
