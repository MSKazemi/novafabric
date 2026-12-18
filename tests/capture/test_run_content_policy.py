"""Resolving a run's content policy (internal, experimental): once, from explicit inputs.

Covers :func:`novafabric.capture._content_policy.resolve_run_content_policy` and
the read-only key loader it uses. The policy decides what a run's capsule keeps
of model-call content; these tests pin how it is chosen, that it cannot change
once chosen, and that every key failure leaves the run without a key rather
than with a fallback.
"""

from __future__ import annotations

import dataclasses
import logging
import os
from pathlib import Path

import pytest

from novafabric.capture import content_digest
from novafabric.capture._content_policy import (
    LEGACY_CONTENT_POLICY,
    REASON_KEY_INSECURE,
    REASON_KEY_LOCATION,
    REASON_KEY_MALFORMED,
    REASON_KEY_MISSING,
    REASON_KEY_REVOKED,
    ContentRetention,
    RunContentPolicy,
    resolve_run_content_policy,
)
from novafabric.capture.capsule import CapsuleWriter
from novafabric.capture.content_digest import (
    KEY_BYTES,
    KEY_FILE_NAME,
    DigestKeyMissingError,
    digest_key_id,
    load_digest_key,
    load_or_create_digest_key,
)
from novafabric.policies.capture_level import CaptureLevel


@pytest.fixture
def key_dir(tmp_path: Path) -> Path:
    """A directory holding a provisioned key, outside every capsule store."""
    directory = tmp_path / "keyhome"
    load_or_create_digest_key(directory)
    return directory


def _preview(key_dir: Path, **kwargs: object) -> RunContentPolicy:
    kwargs.setdefault("environ", {})
    return resolve_run_content_policy(preview=True, key_dir=key_dir, **kwargs)  # type: ignore[arg-type]


# ── without the preview nothing changes and nothing is read ───────────────────


def test_default_is_the_legacy_policy_and_reads_nothing(tmp_path: Path) -> None:
    empty = tmp_path / "nokey"
    policy = resolve_run_content_policy(
        key_dir=empty, environ={"NOVA_CAPTURE_LEVEL": "forensic"}, level="forensic"
    )
    assert policy is LEGACY_CONTENT_POLICY
    assert policy.is_legacy and not policy.has_key
    assert not empty.exists(), "the legacy policy never touches the key directory"


def test_a_writer_without_a_policy_has_the_legacy_policy(tmp_path: Path) -> None:
    assert CapsuleWriter("run-a", tmp_path).content_policy is LEGACY_CONTENT_POLICY
    given = CapsuleWriter("run-b", tmp_path, content_policy=LEGACY_CONTENT_POLICY)
    assert given.content_policy is LEGACY_CONTENT_POLICY


# ── level → retention ─────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("level", "retention"),
    [
        (CaptureLevel.FORENSIC, ContentRetention.FULL),
        ("forensic", ContentRetention.FULL),
        (CaptureLevel.STANDARD, ContentRetention.MINIMIZED),
        (CaptureLevel.MINIMAL, ContentRetention.MINIMIZED),
        # Offline operation is not consent to store content.
        (CaptureLevel.AIR_GAPPED, ContentRetention.MINIMIZED),
        ("air_gapped", ContentRetention.MINIMIZED),
    ],
)
def test_only_forensic_keeps_content(
    key_dir: Path, level: CaptureLevel | str, retention: ContentRetention
) -> None:
    assert _preview(key_dir, level=level).retention is retention


@pytest.mark.parametrize(
    "value",
    ["", "bogus", "Forensic", "FORENSIC", " forensic", "forensic\n", "forensic ", "f" * 1000],
)
def test_anything_not_exactly_a_level_withholds_content(key_dir: Path, value: str) -> None:
    by_argument = _preview(key_dir, level=value)
    by_environment = _preview(key_dir, environ={"NOVA_CAPTURE_LEVEL": value})
    for policy in (by_argument, by_environment):
        assert policy.retention is ContentRetention.MINIMIZED
        assert policy.level is CaptureLevel.STANDARD


def test_environment_level_is_used_when_no_level_is_given(key_dir: Path) -> None:
    assert _preview(key_dir, environ={"NOVA_CAPTURE_LEVEL": "forensic"}).retention is (
        ContentRetention.FULL
    )
    assert _preview(key_dir, environ={}).retention is ContentRetention.MINIMIZED


def test_explicit_level_wins_over_the_environment(key_dir: Path) -> None:
    lowered = _preview(key_dir, level="standard", environ={"NOVA_CAPTURE_LEVEL": "forensic"})
    raised = _preview(key_dir, level="forensic", environ={"NOVA_CAPTURE_LEVEL": "standard"})
    assert lowered.retention is ContentRetention.MINIMIZED
    assert raised.retention is ContentRetention.FULL


def test_os_environ_is_read_when_no_mapping_is_given(
    key_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", "forensic")
    policy = resolve_run_content_policy(preview=True, key_dir=key_dir)
    assert policy.retention is ContentRetention.FULL


@pytest.mark.parametrize(
    "ceiling", [CaptureLevel.STANDARD, CaptureLevel.MINIMAL, CaptureLevel.AIR_GAPPED]
)
def test_a_ceiling_lowers_full_to_minimized(key_dir: Path, ceiling: CaptureLevel) -> None:
    assert _preview(key_dir, level="forensic", ceiling=ceiling).retention is (
        ContentRetention.MINIMIZED
    )


def test_a_ceiling_never_raises_retention(key_dir: Path) -> None:
    assert _preview(key_dir, level="forensic", ceiling=CaptureLevel.FORENSIC).retention is (
        ContentRetention.FULL
    )
    assert _preview(key_dir, level="standard", ceiling=CaptureLevel.FORENSIC).retention is (
        ContentRetention.MINIMIZED
    )


def test_files_in_the_working_directory_are_not_read(
    key_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A workload cannot raise its own retention by writing a config file."""
    workdir = tmp_path / "workload"
    (workdir / ".novafabric").mkdir(parents=True)
    for name in (".novafabric/capture.yaml", "capture.yaml", ".novafabric/config.yaml"):
        (workdir / name).write_text("capture:\n  level: forensic\n  content: full\n")
    monkeypatch.chdir(workdir)
    monkeypatch.setenv("NOVAFABRIC_CONFIG", str(workdir / "capture.yaml"))
    policy = _preview(key_dir, environ={})
    assert policy.retention is ContentRetention.MINIMIZED


# ── fixed for the life of the run ─────────────────────────────────────────────


def test_a_policy_cannot_be_changed(key_dir: Path) -> None:
    policy = _preview(key_dir, level="standard")
    with pytest.raises(dataclasses.FrozenInstanceError):
        policy.retention = ContentRetention.FULL  # type: ignore[misc]
    with pytest.raises(dataclasses.FrozenInstanceError):
        policy.key_id = "0" * 16  # type: ignore[misc]


def test_a_writer_policy_cannot_be_replaced(key_dir: Path, tmp_path: Path) -> None:
    policy = _preview(key_dir, level="standard")
    writer = CapsuleWriter("run-c", tmp_path, content_policy=policy)
    with pytest.raises(AttributeError):
        writer.content_policy = LEGACY_CONTENT_POLICY  # type: ignore[misc]
    assert writer.content_policy is policy


def test_a_later_environment_change_does_not_reach_a_resolved_policy(
    key_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", "standard")
    policy = resolve_run_content_policy(preview=True, key_dir=key_dir)
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", "forensic")
    assert policy.retention is ContentRetention.MINIMIZED


def test_resolution_exports_nothing_to_child_processes(key_dir: Path) -> None:
    before = dict(os.environ)
    policy = _preview(key_dir, level="forensic")
    assert dict(os.environ) == before
    assert policy.key is not None
    assert all(policy.key.hex() not in v.lower() for v in os.environ.values())


# ── the key ──────────────────────────────────────────────────────────────────


def test_a_provisioned_key_is_used_and_kept_out_of_repr(key_dir: Path) -> None:
    policy = _preview(key_dir, level="standard")
    key = load_digest_key(key_dir)
    assert policy.has_key and policy.key == key
    assert policy.key_id == digest_key_id(key)
    assert policy.key_unavailable is None
    assert key.hex() not in repr(policy) and repr(key) not in repr(policy)


def test_load_digest_key_never_creates_a_key(tmp_path: Path) -> None:
    with pytest.raises(DigestKeyMissingError):
        load_digest_key(tmp_path / "home")
    assert not (tmp_path / "home").exists()


def test_load_digest_key_reads_what_load_or_create_provisioned(tmp_path: Path) -> None:
    provisioned = load_or_create_digest_key(tmp_path / "home")
    assert load_digest_key(tmp_path / "home") == provisioned


def _missing(directory: Path) -> None:
    directory.mkdir(parents=True, exist_ok=True)


def _too_long(directory: Path) -> None:
    load_or_create_digest_key(directory)
    path = directory / KEY_FILE_NAME
    path.write_bytes(b"\x01" * (KEY_BYTES + 1))
    path.chmod(0o600)


def _too_short(directory: Path) -> None:
    load_or_create_digest_key(directory)
    path = directory / KEY_FILE_NAME
    path.write_bytes(b"\x01" * (KEY_BYTES - 1))
    path.chmod(0o600)


def _world_readable(directory: Path) -> None:
    load_or_create_digest_key(directory)
    (directory / KEY_FILE_NAME).chmod(0o644)


def _symlink(directory: Path) -> None:
    real = directory.parent / "real-keyhome"
    load_or_create_digest_key(real)
    directory.mkdir(parents=True, exist_ok=True)
    (directory / KEY_FILE_NAME).symlink_to(real / KEY_FILE_NAME)


@pytest.mark.parametrize(
    ("damage", "reason"),
    [
        (_missing, REASON_KEY_MISSING),
        (_too_long, REASON_KEY_MALFORMED),
        (_too_short, REASON_KEY_MALFORMED),
        (_world_readable, REASON_KEY_INSECURE),
        (_symlink, REASON_KEY_INSECURE),
    ],
    ids=["missing", "too-long", "too-short", "world-readable", "symlink"],
)
@pytest.mark.parametrize("level", ["standard", "forensic"])
def test_a_key_that_cannot_be_used_leaves_the_run_without_a_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
    damage: object, reason: str, level: str,
) -> None:
    monkeypatch.setattr(content_digest, "_SHORT_READ_ATTEMPTS", 1)
    directory = tmp_path / "keyhome"
    damage(directory)  # type: ignore[operator]
    before = sorted(p.name for p in directory.iterdir())
    with caplog.at_level(logging.DEBUG):
        policy = _preview(directory, level=level)
    assert not policy.has_key
    assert policy.key is None and policy.key_id is None
    assert policy.key_unavailable == reason
    assert sorted(p.name for p in directory.iterdir()) == before, "no key is created or replaced"
    logged = "\n".join(r.getMessage() for r in caplog.records)
    assert reason in logged
    assert str(directory) not in logged, "the log names the reason, never the path"


def test_a_revoked_key_is_not_used(key_dir: Path) -> None:
    key_id = digest_key_id(load_digest_key(key_dir))
    policy = _preview(key_dir, level="forensic", revoked_key_ids={key_id})
    assert not policy.has_key
    assert policy.key_unavailable == REASON_KEY_REVOKED
    assert policy.retention is ContentRetention.FULL
    other = _preview(key_dir, level="forensic", revoked_key_ids={"0" * 16})
    assert other.has_key


def test_a_key_inside_the_capsule_store_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = tmp_path / "capsules"
    monkeypatch.setenv("NOVAFABRIC_CAPSULE_DIR", str(store))
    inside = store / "keyhome"
    inside.mkdir(parents=True)
    policy = _preview(inside, level="standard")
    assert policy.key_unavailable == REASON_KEY_LOCATION
    assert not (inside / KEY_FILE_NAME).exists()
