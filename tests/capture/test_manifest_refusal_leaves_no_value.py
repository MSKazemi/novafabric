"""A manifest the final gate refuses is not written with the value it refused.

The gate is the last check of ``capsule.yaml``: it refuses to seal a manifest in which a
rule still matches. These tests cover what is on disk when that happens.
"""

from __future__ import annotations

import hashlib
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml

from novafabric import _fast_yaml
from novafabric.capture import finalize, secrets
from novafabric.capture.capsule import CapsuleWriter

RUN_ID = "01AAAAAAAAAAAAAAAAAAAAAAAA"
VALUE = "made-up-value-7731"

_PLACES: dict[str, Callable[[], dict[str, Any]]] = {
    "extensions": lambda: {"extensions": {"x.example": {"token": VALUE}}},
    "metadata": lambda: {"metadata": {"api_key": VALUE}},
    "command": lambda: {"command": ["prog", {"client_secret": VALUE}]},
}


def _manifest(extra: dict[str, Any]) -> dict[str, Any]:
    return {"run_id": RUN_ID, "status": "success", "command": [], **extra}


def _finalize(tmp_path: Path, manifest: dict[str, Any]) -> tuple[finalize.FinalizeResult, Path]:
    writer = CapsuleWriter(run_id=RUN_ID, base_dir=tmp_path)
    writer.open()
    result = finalize.finalize_in_process_capsule(
        writer.capsule_dir, manifest, run_id=RUN_ID, writer=writer
    )
    return result, writer.capsule_dir


def _holding(root: Path, value: str) -> list[str]:
    return [p.name for p in root.rglob("*") if p.is_file() and value.encode() in p.read_bytes()]


@pytest.fixture
def written(monkeypatch: pytest.MonkeyPatch) -> list[bytes]:
    """Every whole-file write of the capsule writer, also those replaced later."""
    seen: list[bytes] = []
    write_bytes = CapsuleWriter.write_bytes

    def spy(self: CapsuleWriter, filename: str, content: bytes) -> None:
        seen.append(content)
        write_bytes(self, filename, content)

    monkeypatch.setattr(CapsuleWriter, "write_bytes", spy)
    return seen


@pytest.fixture
def redaction_misses_names(monkeypatch: pytest.MonkeyPatch) -> None:
    """Redaction leaves a value that only its key names, whatever the rules of the day mask."""
    monkeypatch.setattr(secrets, "_redact_named", lambda name, value, *a, **k: value)
    monkeypatch.setattr(secrets, "_mask_password_field", lambda key, value, *a, **k: value)
    monkeypatch.setattr(secrets, "_mask_named_lines", lambda value, *a, **k: value)
    monkeypatch.setattr(secrets, "_mask_held_secrets", lambda value, *a, **k: value)


@pytest.mark.parametrize("place", sorted(_PLACES))
@pytest.mark.usefixtures("redaction_misses_names")
def test_refused_value_is_never_written(
    tmp_path: Path,
    place: str,
    written: list[bytes],
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    result, capsule_dir = _finalize(tmp_path, _manifest(_PLACES[place]()))

    assert _holding(tmp_path, VALUE) == []
    assert not any(VALUE.encode() in content for content in written)
    assert VALUE not in str(result.manifest)
    out = capsys.readouterr()
    assert VALUE not in out.out + out.err + caplog.text
    # Still fail-closed: the capsule is not sealed, and says why.
    assert result.sealed is False
    assert "manifest gate refused to seal" in (result.unsealed_reason or "")
    stored = yaml.safe_load((capsule_dir / "capsule.yaml").read_text())
    assert "manifest gate refused to seal" in stored["metadata"]["finalization_error"]
    assert "[REDACTED:named-secret-value]" in str(stored)


@pytest.mark.usefixtures("redaction_misses_names")
def test_proof_holds_no_digest_of_a_manifest_with_the_value(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    digests: list[str] = []
    dump = _fast_yaml.dump

    def spy(*args: Any, **kwargs: Any) -> Any:
        text = dump(*args, **kwargs)
        if VALUE in text:
            digests.append(hashlib.sha256(text.encode()).hexdigest())
        return text

    monkeypatch.setattr(_fast_yaml, "dump", spy)
    _, capsule_dir = _finalize(tmp_path, _manifest(_PLACES["extensions"]()))

    proof = (capsule_dir / "redaction-proof.json").read_text()
    assert digests  # the value was serialised in memory
    assert not [d for d in digests if d in proof]


def test_value_under_a_key_is_not_left_on_disk(tmp_path: Path) -> None:
    """With the rules as they are: sealed or not, the value is in no file."""
    _finalize(tmp_path, _manifest(_PLACES["extensions"]()))

    assert _holding(tmp_path, VALUE) == []


def test_failed_first_write_records_no_value(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The finalization-failure path starts from the manifest as the caller built it."""

    def fail(*args: Any, **kwargs: Any) -> Any:
        raise OSError("disk full")

    monkeypatch.setattr(finalize, "write_redacted_manifest", fail)
    manifest = _manifest(_PLACES["extensions"]())
    manifest["command"] = ["prog", "--token", "made-up-flag-value"]

    result, capsule_dir = _finalize(tmp_path, manifest)

    assert result.sealed is False
    assert (capsule_dir / "capsule.yaml").is_file()
    assert _holding(tmp_path, VALUE) == []
    assert _holding(tmp_path, "made-up-flag-value") == []


def test_failure_path_never_raises_on_a_value_it_cannot_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*args: Any, **kwargs: Any) -> Any:
        raise OSError("disk full")

    monkeypatch.setattr(secrets.SecretScannerV0, "scan_and_redact", fail)
    manifest = _manifest({"extensions": {"x.example": {"thing": threading.Lock()}}})

    result, _ = _finalize(tmp_path, manifest)

    assert result.sealed is False


# ── a value that only the line `key: value` names is masked, so the capsule seals ──

_SHAPED = "x9abc" + "12345"
_MASKED = "[REDACTED:named-secret-value]"

#: Manifest entries that string-by-string redaction leaves and the gate refuses.
_LINE_ONLY: dict[str, dict[str, Any]] = {
    "space after a brace": {"password": _SHAPED + "} "},
    "more words": {"password": _SHAPED + " and more"},
    "a quote inside": {"password": _SHAPED + '"tail'},
    "a second line": {"password": _SHAPED + "\nsecond line"},
    "a longer name": {"MY_PASSWORD": _SHAPED + "} "},
    "nested": {"a": {"b": [{"password": _SHAPED + "} "}]}},
    "token": {"token": _SHAPED},
    "api key": {"api_key": _SHAPED},
}


@pytest.mark.parametrize("case", sorted(_LINE_ONLY))
def test_a_value_only_its_line_names_is_masked(tmp_path: Path, case: str) -> None:
    scanner = secrets.SecretScannerV0(capsule_dir=tmp_path, run_id=RUN_ID)

    original = {"extensions": _LINE_ONLY[case]}
    redacted, target, findings = scanner.redact_manifest(original)

    # A person chose the value: no plain digest of the text that held it is kept.
    plain = hashlib.sha256(_fast_yaml.dump(original).encode()).hexdigest()
    assert target["hash_before_redaction"] != f"sha256:{plain}"
    text = scanner.assert_manifest_clean(redacted)
    # A key that says it holds an API key is masked by its field rule; the finding still
    # names the rule that read the manifest's text.
    marker = "[REDACTED:api-key-field]" if case == "api key" else _MASKED
    assert _SHAPED not in text and marker in text
    assert "named-secret-value" in {f["rule_id"] for f in findings}


def test_a_value_only_its_line_names_no_longer_refuses_the_capsule(tmp_path: Path) -> None:
    manifest = _manifest({"extensions": {"x.example": {"password": _SHAPED + "} "}}})

    result, capsule_dir = _finalize(tmp_path, manifest)

    stored = yaml.safe_load((capsule_dir / "capsule.yaml").read_text())
    assert "finalization_error" not in (stored.get("metadata") or {})
    assert stored["extensions"]["x.example"]["password"] == _MASKED
    assert "manifest gate" not in (result.unsealed_reason or "")
    assert _holding(tmp_path, _SHAPED) == []


@pytest.mark.parametrize("value", [_SHAPED + "} ", "env:MY_VALUE_1", "plain words"])
def test_the_line_check_changes_nothing_the_gate_accepts(tmp_path: Path, value: str) -> None:
    scanner = secrets.SecretScannerV0(capsule_dir=tmp_path, run_id=RUN_ID)

    redacted, _, _ = scanner.redact_manifest({"note": value, "next_token": "abc12345x"})

    assert redacted == {"note": value, "next_token": "abc12345x"}


# ── the failure path masks what only a flag or a name marks, at any depth ──

_HELD_VALUE = "x9abc" + "12345"

#: Entries in which nothing but a flag or a name beside the value says that it is a secret.
_NAMED_ELSEWHERE: dict[str, dict[str, Any]] = {
    "a flag in a nested command": {
        "extensions": {"x.example": {"command": ["p", "--token", _HELD_VALUE]}}
    },
    "a flag in a nested argv": {
        "extensions": {"x.example": {"argv": ["p", f"--api-key={_HELD_VALUE}"]}}
    },
    "a nested shell line": {
        "extensions": {"x.example": {"command": ["sh", "-c", f"p --token {_HELD_VALUE}"]}}
    },
    "a name before a value in a command": {"command": ["p", "client_secret:", _HELD_VALUE]},
    "a password name and value": {
        "metadata": {"env": [{"name": "DB_PASSWORD", "value": _HELD_VALUE}]}
    },
    "a password list": {"extensions": {"x.example": {"password": [_HELD_VALUE]}}},
}


@pytest.mark.parametrize("case", sorted(_NAMED_ELSEWHERE))
def test_failure_path_masks_what_a_flag_or_a_name_marks(
    tmp_path: Path, case: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*args: Any, **kwargs: Any) -> Any:
        raise OSError("disk full")

    monkeypatch.setattr(finalize, "write_redacted_manifest", fail)

    result, capsule_dir = _finalize(tmp_path, _manifest(_NAMED_ELSEWHERE[case]))

    assert result.sealed is False
    assert (capsule_dir / "capsule.yaml").is_file()
    assert _holding(tmp_path, _HELD_VALUE) == []
    assert _HELD_VALUE not in str(result.manifest)
