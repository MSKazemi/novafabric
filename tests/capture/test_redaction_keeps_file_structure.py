"""A masked value keeps its type: YAML and JSON capsule files still parse after redaction.

The redaction marker starts with ``[``, which YAML reads as a list when it is a whole
unquoted scalar, and which is not JSON outside a string. These tests parse each file after
redaction and assert the types, not only that the secret is gone.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from novafabric.capture import orchestrator as orch_mod
from novafabric.capture.orchestrator import CaptureOrchestrator
from novafabric.capture.secrets import SecretScannerV0, redact_record_line
from novafabric.cli.main import app

RUN_ID = "01HXAY7M5JZ8R7K4P9DPBYK2WX"

# Assembled at runtime: no contiguous provider-shaped token in the source bytes.
GITHUB_TOKEN = "ghp" + "_" + "Ab3dEf6hIj" * 3 + "Kl3mNp"
AWS_SECRET = ("Ab3dEf6hIj/+" * 4)[:40]
#: 64 digits: the bare-hex rule reads it although it is a JSON or YAML number.
NUMBER_SECRET = "7351902846" * 6 + "4821"


def _capture(tmp_path: Path) -> Path:
    result = CaptureOrchestrator(base_dir=tmp_path / "runs").run(
        command=[sys.executable, "-c", "print('ok')"]
    )
    return result.capsule_dir


def _manifest(capsule: Path) -> dict[str, Any]:
    loaded = yaml.safe_load((capsule / "capsule.yaml").read_text())
    assert isinstance(loaded, dict)
    return loaded


def _plant(capsule: Path, name: str, change: Any) -> None:
    data = yaml.safe_load((capsule / name).read_text())
    change(data)
    (capsule / name).write_text(yaml.dump(data, allow_unicode=True))


def _assert_gone(capsule: Path, secret: str) -> None:
    for path in capsule.rglob("*"):
        if path.is_file() and not path.is_symlink():
            assert secret.encode() not in path.read_bytes(), path.name


@pytest.mark.parametrize("strategy", ["mask", "hash", "drop"])
def test_redact_keeps_whole_manifest_values_strings(tmp_path: Path, strategy: str) -> None:
    capsule = _capture(tmp_path)

    def change(manifest: dict[str, Any]) -> None:
        manifest["working_directory"] = GITHUB_TOKEN
        manifest["command"] = ["tool", GITHUB_TOKEN]

    _plant(capsule, "capsule.yaml", change)

    args = ["redact", str(capsule)]
    if strategy != "mask":
        args += ["--strategy-override", f"github-token:{strategy}"]
    result = CliRunner().invoke(app, args)
    assert result.exit_code == 0, result.output

    manifest = _manifest(capsule)
    assert isinstance(manifest["working_directory"], str)
    assert [type(word) for word in manifest["command"]] == [str, str]
    if strategy == "drop":
        assert manifest["working_directory"] == ""
    else:
        assert manifest["working_directory"].startswith("[REDACTED:github-token")
    _assert_gone(capsule, GITHUB_TOKEN)
    valid = CliRunner().invoke(app, ["validate", str(capsule)])
    assert valid.exit_code == 0, valid.output


def test_redact_keeps_the_manifest_readable_when_text_follows_the_secret(
    tmp_path: Path,
) -> None:
    capsule = _capture(tmp_path)
    _plant(
        capsule, "capsule.yaml",
        lambda m: m.update(working_directory=f"{GITHUB_TOKEN}/project"),
    )

    result = CliRunner().invoke(app, ["redact", str(capsule)])
    assert result.exit_code == 0, result.output

    assert _manifest(capsule)["working_directory"] == "[REDACTED:github-token]/project"
    again = CliRunner().invoke(app, ["redact", str(capsule)])
    assert again.exit_code == 0, again.output


def test_redact_masks_list_items_and_numbers_in_the_manifest_as_strings(tmp_path: Path) -> None:
    capsule = _capture(tmp_path)

    def change(manifest: dict[str, Any]) -> None:
        manifest["working_directory"] = GITHUB_TOKEN
        manifest["metadata"]["aws_secret_access_key"] = [AWS_SECRET]
        manifest["metadata"]["job"] = int(NUMBER_SECRET)

    _plant(capsule, "capsule.yaml", change)

    result = CliRunner().invoke(app, ["redact", str(capsule)])
    assert result.exit_code == 0, result.output

    metadata = _manifest(capsule)["metadata"]
    assert metadata["job"].startswith("[REDACTED:")
    assert [type(v) for v in metadata["aws_secret_access_key"]] == [str]
    _assert_gone(capsule, AWS_SECRET)
    _assert_gone(capsule, NUMBER_SECRET)


def test_redact_keeps_env_lock_values_strings(tmp_path: Path) -> None:
    capsule = _capture(tmp_path)
    _plant(capsule, "env.lock", lambda lock: lock["locale"].update(lang=GITHUB_TOKEN))

    result = CliRunner().invoke(app, ["redact", str(capsule)])
    assert result.exit_code == 0, result.output

    lock = yaml.safe_load((capsule / "env.lock").read_text())
    assert lock["locale"]["lang"] == "[REDACTED:github-token]"


def test_redact_keeps_json_and_jsonl_parseable_when_a_number_is_masked(
    tmp_path: Path,
) -> None:
    capsule = _capture(tmp_path)
    with (capsule / "trace.jsonl").open("a") as handle:
        handle.write('{"id":%s,"kept":7}\n' % NUMBER_SECRET)
    (capsule / "outputs").mkdir(exist_ok=True)
    (capsule / "outputs" / "result.json").write_text(
        '{\n  "id": %s,\n  "kept": 7\n}\n' % NUMBER_SECRET
    )

    result = CliRunner().invoke(app, ["redact", str(capsule)])
    assert result.exit_code == 0, result.output

    lines = [
        json.loads(line) for line in (capsule / "trace.jsonl").read_text().splitlines()
    ]
    output = json.loads((capsule / "outputs" / "result.json").read_text())
    for record in (lines[-1], output):
        assert record["id"].startswith("[REDACTED:")
        assert record["kept"] == 7
    _assert_gone(capsule, NUMBER_SECRET)


def test_redact_leaves_the_rest_of_a_file_as_written_when_it_still_parses(
    tmp_path: Path,
) -> None:
    text = f"# written by hand\nnote: see {GITHUB_TOKEN} here\nrun_id: {RUN_ID}\n"
    (tmp_path / "capsule.yaml").write_text(text)

    SecretScannerV0(capsule_dir=tmp_path, run_id=RUN_ID).scan_and_redact()

    assert (tmp_path / "capsule.yaml").read_text() == text.replace(
        GITHUB_TOKEN, "[REDACTED:github-token]"
    )


def test_capture_time_scan_keeps_replay_yaml_values_strings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = orch_mod.minimal_replay_policy

    def _leaky_policy() -> dict[str, Any]:
        policy = dict(real())
        policy["note"] = GITHUB_TOKEN
        return policy

    monkeypatch.setattr(orch_mod, "minimal_replay_policy", _leaky_policy)

    capsule = _capture(tmp_path)

    policy = yaml.safe_load((capsule / "replay.yaml").read_text())
    assert policy["note"] == "[REDACTED:github-token]"
    _assert_gone(capsule, GITHUB_TOKEN)


def test_a_proxy_record_line_stays_json_when_a_number_is_masked() -> None:
    line = redact_record_line('{"id":%s,"kept":7}' % NUMBER_SECRET)

    record = json.loads(line)
    assert record["id"].startswith("[REDACTED:")
    assert record["kept"] == 7
    assert NUMBER_SECRET not in line
