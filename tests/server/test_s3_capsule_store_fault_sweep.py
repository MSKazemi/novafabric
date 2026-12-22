"""A publish that fails at ANY step never leaves a half capsule behind.

The single-failure tests in ``test_s3_capsule_store.py`` pick three moments. This
sweeps every call a publish makes: the store is made to fail before call *k*, and
(for writes) to lose the answer after call *k*. Whatever happened, afterwards:

* a capsule that is visible is complete, verifies and equals the original;
* a capsule that was acknowledged is visible;
* a capsule that is not visible is not listed, and the same upload then succeeds;
* a capsule that is visible but was not acknowledged is refused on retry (never
  stored twice).
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

pytest.importorskip("fastapi")

from _sealed_capsule import seal_home, sealed_capsule, tree, verifies  # noqa: E402

from novafabric.server.capsule_store import (  # noqa: E402
    CapsuleAlreadyStoredError,
    CapsuleStoreError,
)
from novafabric.server.s3_capsule_store import UNREADABLE_STATUS, S3CapsuleStore  # noqa: E402
from novafabric.storage.nova_object_store import NovaObjectStore  # noqa: E402

from ._fake_s3 import FakeS3  # noqa: E402


@pytest.fixture
def template(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, str]:
    seal_home(tmp_path / "home", monkeypatch)
    path = sealed_capsule(tmp_path / "template" / "capsule", {"logs/note.txt": "one"})
    import yaml

    return path, str(yaml.safe_load((path / "capsule.yaml").read_text())["run_id"])


def _fresh(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, template: Path, name: str
) -> tuple[FakeS3, S3CapsuleStore, Path]:
    bucket = FakeS3()
    monkeypatch.setattr(NovaObjectStore, "_get_client", lambda _self: bucket)
    staged = tmp_path / name / "capsule"
    shutil.copytree(template, staged)
    store = S3CapsuleStore(
        NovaObjectStore(bucket="evidence"), prefix="nova", staging_dir=tmp_path / name / "staging"
    )
    return bucket, store, staged


def _calls_of_a_clean_publish(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, template: Path, run_id: str
) -> list[tuple[str, str]]:
    bucket, store, staged = _fresh(tmp_path, monkeypatch, template, "clean")
    store.publish(staged, run_id)
    return list(bucket.calls)


def _check_afterwards(
    store: S3CapsuleStore,
    bucket: FakeS3,
    staged: Path,
    run_id: str,
    original: dict[str, bytes | None],
    *,
    acknowledged: bool,
    where: str,
) -> None:
    bucket.fail = lambda _op, _key: None
    bucket.after = lambda _op, _key: None
    visible = store.exists(run_id)
    listed = list(store.scan_manifests())
    assert not any(m.get("status") == UNREADABLE_STATUS for m in listed), where
    if acknowledged:
        assert visible, where
    if visible:
        with store.materialize(run_id) as cdir:
            assert verifies(cdir), where
            assert tree(cdir) == original, where
        assert [m["run_id"] for m in listed] == [run_id], where
        if not acknowledged:
            with pytest.raises(CapsuleAlreadyStoredError):
                store.publish(staged, run_id)
    else:
        assert listed == [], where
        store.publish(staged, run_id)  # the same upload now goes through
        with store.materialize(run_id) as cdir:
            assert tree(cdir) == original, where


def _publish(store: S3CapsuleStore, staged: Path, run_id: str) -> bool:
    """True when the store acknowledged the publish; a refusal must be a CapsuleStoreError."""
    try:
        store.publish(staged, run_id)
    except CapsuleStoreError:
        return False
    return True


def test_a_failure_before_any_call_of_a_publish_leaves_no_half_capsule(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, template: tuple[Path, str]
) -> None:
    path, run_id = template
    original = tree(path)
    calls = _calls_of_a_clean_publish(tmp_path, monkeypatch, path, run_id)
    assert len(calls) >= 10  # the sweep must cover real work: files, read-backs, the commit

    outcomes: list[bool] = []
    for k in range(len(calls)):
        bucket, store, staged = _fresh(tmp_path, monkeypatch, path, f"before-{k}")
        seen = {"n": 0}

        def fail(_op: str, _key: str, k: int = k, seen: dict[str, int] = seen) -> Exception | None:
            seen["n"] += 1
            return ConnectionError("down") if seen["n"] == k + 1 else None

        bucket.fail = fail
        acknowledged = _publish(store, staged, run_id)
        outcomes.append(acknowledged)
        _check_afterwards(
            store, bucket, staged, run_id, original,
            acknowledged=acknowledged, where=f"failed before call {k}: {calls[k]}",
        )
    assert outcomes.count(False) >= len(calls) - 3  # the sweep did make publishes fail


def test_a_lost_answer_after_any_write_of_a_publish_leaves_no_half_capsule(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, template: tuple[Path, str]
) -> None:
    path, run_id = template
    original = tree(path)
    writes = [c for c in _calls_of_a_clean_publish(tmp_path, monkeypatch, path, run_id) if c[0] == "put"]
    assert len(writes) >= 5

    outcomes: list[bool] = []
    for k, write in enumerate(writes):
        bucket, store, staged = _fresh(tmp_path, monkeypatch, path, f"after-{k}")
        seen = {"n": 0}

        def lose(_op: str, _key: str, k: int = k, seen: dict[str, int] = seen) -> None:
            seen["n"] += 1
            if seen["n"] == k + 1:
                raise ConnectionError("answer lost")

        bucket.after = lose  # runs after a put took effect
        acknowledged = _publish(store, staged, run_id)
        outcomes.append(acknowledged)
        _check_afterwards(
            store, bucket, staged, run_id, original,
            acknowledged=acknowledged, where=f"answer lost after write {k}: {write}",
        )
    # A lost answer to a file write fails the publish; a lost answer to the commit is
    # settled by reading it back, so the last write is acknowledged.
    assert outcomes[-1] is True
    assert outcomes[:-1].count(False) == len(writes) - 1


