"""A command that rewrites ``capsule.yaml`` follows holds and WORM locks and is recorded.

``nova consent``, ``nova insurance``, ``nova provenance`` and ``nova science`` add a facet to
a stored capsule. They follow the limits ``nova redact`` follows, and each write leaves one
``capsule.rewrite`` entry in the audit log.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from pathlib import Path

import pytest
import yaml
from trust._provenance_fixtures import IMAGE_BYTES, a_capsule, a_manifest
from typer.testing import CliRunner

from novafabric.audit import AuditLog, resolve_audit_log_path
from novafabric.cli.main import app
from novafabric.trust.provenance.watermark import SOFT_BINDING_LABEL

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "risk-transfer"
CONSENT = [
    "consent", "record", "--consent-id", "c-1", "--subject", "human:did:example:bob",
    "--purpose", "dpv:ServiceProvision", "--scope", "dpv:Store",
    "--given-at", "2026-07-16T00:00:00Z",
]  # fmt: skip
SCIENCE = ["science", "receipt", "build", "--env", "sha256:" + "a" * 64, "--write"]

#: The command as the audit entry names it, its arguments, and its refusal exit code.
WRITERS = [
    pytest.param("nova consent record", CONSENT, 1, id="consent-record"),
    pytest.param(
        "nova consent withdraw", ["consent", "withdraw", "--consent-id", "c-0"], 1,
        id="consent-withdraw",
    ),
    pytest.param(
        "nova insurance liability show",
        ["insurance", "liability", "show", "--chain", str(FIXTURES / "liability-chain-valid.json"),
         "--write"],
        2, id="liability",
    ),
    pytest.param(
        "nova insurance sla verify",
        ["insurance", "sla", "verify", "--sla", str(FIXTURES / "sla-terms-valid.json"),
         "--observed", "99.2", "--write"],
        2, id="sla",
    ),
    pytest.param(
        "nova insurance coverage check",
        ["insurance", "coverage", "check",
         "--exclusions", str(FIXTURES / "coverage-exclusions-cg4047.json"),
         "--facts", str(FIXTURES / "coverage-facts-valid.json"),
         "--event-kind", "erroneous_output", "--write"],
        2, id="coverage",
    ),
    pytest.param("nova provenance bind", ["provenance", "bind", "--write"], 1, id="bind"),
    pytest.param(
        "nova provenance watermark show",
        ["provenance", "watermark", "show", "--bind", "--write"], 1, id="watermark",
    ),
    pytest.param("nova science receipt build", SCIENCE, 2, id="science"),
]  # fmt: skip


@pytest.fixture
def capsule(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A capsule every command can write to, with one consent receipt (``c-0``) to withdraw."""
    home = tmp_path / "nf"
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    monkeypatch.chdir(tmp_path)
    media = a_manifest()
    media["manifests"]["urn:manifest:1"]["assertions"].append(
        {"label": SOFT_BINDING_LABEL, "data": {"present": True}}
    )
    path = a_capsule(home / "capsules", blob=IMAGE_BYTES, sidecar=media)
    manifest = yaml.safe_load((path / "capsule.yaml").read_text())
    (path / "capsule.yaml").write_text(yaml.safe_dump({**manifest, "run_id": path.name}))
    args = [*CONSENT, "--capsule", str(path)]
    args[args.index("c-1")] = "c-0"
    result = CliRunner().invoke(app, args)
    assert result.exit_code == 0, result.output
    if resolve_audit_log_path().exists():
        resolve_audit_log_path().unlink()
    return path


def _run(args: list[str], capsule: Path | str) -> tuple[int, str]:
    result = CliRunner().invoke(app, [*args, "--capsule", str(capsule)])
    return result.exit_code, " ".join(result.output.split())


def _registry(capsule: Path) -> Path:
    registry = capsule.parents[1] / "registries" / "other"
    registry.mkdir(parents=True, exist_ok=True)
    return registry


def _hold(capsule: Path) -> None:
    from novafabric.retention.holds import place_hold

    place_hold("other", "case 1", actor="t")


def _damaged_ledger(capsule: Path) -> None:
    (_registry(capsule) / "holds.jsonl").write_text("{broken\n")


def _worm_lock(capsule: Path) -> None:
    from novafabric.storage._local_worm import LocalWormAdapter

    LocalWormAdapter(_registry(capsule) / "worm.db").put(capsule.name, b"x", retention_days=30)


def _damaged_worm(capsule: Path) -> None:
    (_registry(capsule) / "worm.db").write_bytes(b"not a database, whatever its name says")


def _snapshot(capsule: Path) -> dict[str, bytes]:
    return {str(p.relative_to(capsule)): p.read_bytes() for p in capsule.rglob("*") if p.is_file()}


def _entries() -> list[tuple[str, str, dict[str, object]]]:
    log = resolve_audit_log_path()
    if not log.exists():
        return []
    return [
        (e.resource_id, e.actor, e.details)
        for e in AuditLog(log).query()
        if e.event_type.value == "capsule.rewrite"
    ]


@pytest.mark.parametrize(("command", "args", "refused"), WRITERS)
def test_a_held_capsule_keeps_its_manifest(
    capsule: Path, command: str, args: list[str], refused: int
) -> None:
    _hold(capsule)
    before = _snapshot(capsule)
    code, output = _run(args, capsule)
    assert code == refused, output
    assert "legal hold" in output and "Nothing was changed" in output
    assert _snapshot(capsule) == before
    assert _entries() == []


@pytest.mark.parametrize(
    ("limit", "said"),
    [
        pytest.param(_damaged_ledger, "legal hold", id="damaged-ledger"),
        pytest.param(_worm_lock, "WORM lock", id="worm-lock"),
        pytest.param(_damaged_worm, "cannot be read", id="damaged-worm"),
    ],
)
@pytest.mark.parametrize("flags", [[], ["--force-unseal"]])
def test_every_limit_counts_and_no_flag_overrides_it(
    capsule: Path, limit: Callable[[Path], None], said: str, flags: list[str]
) -> None:
    limit(capsule)
    before = _snapshot(capsule)
    code, output = _run([*SCIENCE, *flags], capsule)
    assert code == 2, output
    assert said in output
    assert _snapshot(capsule) == before


def test_a_lock_is_found_when_the_capsule_is_named_as_the_working_directory(
    capsule: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _worm_lock(capsule)
    monkeypatch.chdir(capsule)
    code, output = _run(SCIENCE, ".")
    assert code == 2, output
    assert "WORM lock" in output


def test_a_dry_run_and_a_read_are_not_refused(capsule: Path) -> None:
    _hold(capsule)
    for args in (
        [*CONSENT, "--dry-run"],
        ["consent", "show"],
        [arg for arg in SCIENCE if arg != "--write"],
        ["provenance", "bind"],
    ):
        code, output = _run(args, capsule)
        assert code == 0, output
    assert _entries() == []


@pytest.mark.parametrize(("command", "args", "refused"), WRITERS)
def test_a_write_leaves_one_audit_entry(
    capsule: Path, command: str, args: list[str], refused: int
) -> None:
    replaced = hashlib.sha256((capsule / "capsule.yaml").read_bytes()).hexdigest()
    code, output = _run(args, capsule)
    assert code == 0, output
    ((run, actor, details),) = _entries()
    assert (run, actor) == (capsule.name, "cli-user")
    assert details == {
        "command": command,
        "capsule_dir": str(capsule.parent),
        "completed": True,
        "run_id": capsule.name,
        "replaced_manifest_sha256": replaced,
        "seal_overridden": False,
    }
    assert hashlib.sha256((capsule / "capsule.yaml").read_bytes()).hexdigest() != replaced


def test_the_entry_says_that_a_seal_was_overridden(capsule: Path) -> None:
    (capsule / ".seal").mkdir()
    code, output = _run(SCIENCE, capsule)
    assert code == 2 and "--force-unseal" in output
    assert _entries() == []
    code, output = _run([*SCIENCE, "--force-unseal"], capsule)
    assert code == 0, output
    assert "WARNING: capsule.yaml of a SEALED capsule was rewritten" in output
    ((_, _, details),) = _entries()
    assert details["seal_overridden"] is True


@pytest.mark.parametrize(("command", "args", "refused"), WRITERS)
def test_with_no_room_in_the_audit_log_nothing_is_changed(
    capsule: Path,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    command: str,
    args: list[str],
    refused: int,
) -> None:
    (tmp_path / "a-file").write_text("")
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "a-file" / "audit.jsonl"))
    before = _snapshot(capsule)
    code, output = _run(args, capsule)
    assert code == refused, output
    assert "nothing was changed" in output
    assert _snapshot(capsule) == before


def test_an_entry_that_fails_after_the_write_is_printed(
    capsule: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def full(self: object, **kwargs: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(AuditLog, "append", full)
    before = _snapshot(capsule)
    code, output = _run(SCIENCE, capsule)
    assert code == 1, output
    assert '"event_type": "capsule.rewrite"' in output
    assert _snapshot(capsule) != before
