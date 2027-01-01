"""The value after ``--password`` / ``--token`` / ``--api-key`` never reaches a capsule.

Every value here is synthetic.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

from novafabric.capture.orchestrator import CaptureOrchestrator
from novafabric.capture.secrets import SecretScannerV0, mask_secret_flag_values

RUN_ID = "01HX0000000000000000000000"
MARK = "[REDACTED:secret-flag-value]"
PW = "synthetic-pw-NOT-REAL"


@pytest.mark.parametrize(
    "flag",
    [
        "--password", "--passwd", "--passphrase", "--token", "--api-key", "--api_key",
        "--apikey", "--secret", "--client-secret", "--secret-key", "--db-password",
        "--auth-token", "--access-token", "--openai-api-key", "--Password", "-token",
        "--access-key", "--access_key", "--accesskey", "--s3-access-key", "--secret-access-key",
    ],
)
def test_the_value_after_a_secret_flag_is_masked(flag: str) -> None:
    assert mask_secret_flag_values(["tool", flag, PW, "x"]) == ["tool", flag, MARK, "x"]
    assert mask_secret_flag_values(["tool", f"{flag}={PW}"]) == ["tool", f"{flag}={MARK}"]


def test_a_value_that_starts_with_one_dash_is_still_a_value() -> None:
    assert mask_secret_flag_values(["t", "--token", "-" + PW]) == ["t", "--token", MARK]


@pytest.mark.parametrize(
    "argv",
    [
        ["t", "--password", "--verbose"],
        ["t", "--password", "-v"],
        ["t", "--password-stdin", "name"],
        ["t", "--password-file", "/run/secrets/pw"],
        ["t", "--token-file=/run/secrets/t"],
        ["t", "--private-key", "/home/u/.ssh/id_ed25519"],
        ["t", "--key", "/etc/tls/server.key"],
        ["t", "--access-key-file", "/run/secrets/ak"],
        ["t", "--pwd", "/work"],
        ["t", "--access-keyspace", "app"],
        ["t", "--no-password", "mydb"],
        ["t", "--max-tokens", "100"],
        ["t", "--max-token", "100"],
        ["t", "--eos-token", "</s>"],
        ["t", "--pad-token", "[PAD]"],
        ["t", "--tokenizer", "bert-base"],
        ["t", "--password"],
        ["t", "--password="],
        ["t", "password", "reset"],
        ["t", "--token", "-"],
    ],
)
def test_other_arguments_are_left_alone(argv: list[str]) -> None:
    assert mask_secret_flag_values(argv) == argv


@pytest.mark.parametrize("flag", ["--show-token", "--print-secret", "--ask-password"])
def test_a_switch_does_not_take_the_next_argument(flag: str) -> None:
    argv = ["tool", flag, "script.py"]
    assert mask_secret_flag_values(argv) == argv
    shell = ["sh", "-c", f"tool {flag} script.py"]
    assert mask_secret_flag_values(shell) == shell
    # A value given with "=" is explicit, so it is still masked.
    assert mask_secret_flag_values(["tool", f"{flag}=abc"]) == ["tool", f"{flag}={MARK}"]


def test_a_shell_command_string_is_masked_too() -> None:
    masked = mask_secret_flag_values(
        ["bash", "-c", f"tool --password {PW} --token='{PW} two' && echo ok"]
    )
    assert masked == ["bash", "-c", f"tool --password {MARK} --token={MARK} && echo ok"]
    kept = ["sh", "-c", 'tool --password "$PASSWORD"']
    assert mask_secret_flag_values(kept) == kept
    prose = ["ask", "explain what --token does"]
    assert mask_secret_flag_values(prose) == prose


def test_the_manifest_redaction_masks_command_and_argv_and_records_it(tmp_path: Path) -> None:
    manifest = {
        "command": ["tool", "--password", PW],
        "facets": {"x": {"argv": ["py", f"--api-key={PW}"]}},
    }
    scanner = SecretScannerV0(capsule_dir=tmp_path, run_id=RUN_ID)
    redacted, target, findings = scanner.redact_manifest(manifest)
    assert PW not in yaml.dump(redacted)
    assert redacted["command"] == ["tool", "--password", MARK]
    assert [f["rule_id"] for f in findings] == ["secret-flag-value"] * 2
    assert target["findings_count"] == 2
    assert manifest["command"][2] == PW  # the input is not mutated
    again, _, none = scanner.redact_manifest(redacted)
    assert again == redacted and none == []


def test_a_value_the_pack_masks_whole_keeps_its_rule(tmp_path: Path) -> None:
    token = "ghp_" + "NOTAREAL0token1value2for3tests4only5"
    scanner = SecretScannerV0(capsule_dir=tmp_path, run_id=RUN_ID)
    redacted, _, findings = scanner.redact_manifest({"command": ["t", "--token", token]})
    assert redacted["command"][2] == "[REDACTED:github-token]"
    assert [f["rule_id"] for f in findings] == ["github-token"]


def test_a_captured_run_holds_no_flag_value_anywhere(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import novafabric.lineage._ol_transport as transport

    events: list[Any] = []
    monkeypatch.setattr(transport, "is_configured", lambda: True)
    monkeypatch.setattr(transport, "emit_if_configured", events.extend)
    # The workload itself must still get the real values.
    check = f"import sys; sys.exit(0 if sys.argv[2] == {PW[::-1]!r}[::-1] else 3)"
    command = [sys.executable, "-c", check, "--password", PW, f"--api-key={PW}"]

    result = CaptureOrchestrator(base_dir=tmp_path / "runs").run(command=command)

    assert result.exit_code == 0
    for path in result.capsule_dir.rglob("*"):
        if path.is_file():
            assert PW.encode() not in path.read_bytes(), path.name
    manifest = yaml.safe_load((result.capsule_dir / "capsule.yaml").read_text())
    assert manifest["command"][-2:] == [MARK, f"--api-key={MARK}"]
    span = json.loads((result.capsule_dir / "trace.jsonl").read_text().splitlines()[-1])
    assert span["attributes"]["command"][-2:] == [MARK, f"--api-key={MARK}"]
    assert len(events) >= 2
    assert PW not in json.dumps(events, default=str)


@pytest.mark.parametrize(
    ("argv", "masked"),
    [
        (["curl", "-u", f"admin:{PW}", "x"], ["curl", "-u", f"admin:{MARK}", "x"]),
        (["curl", f"-sSuadmin:{PW}"], ["curl", f"-sSuadmin:{MARK}"]),
        (["curl", f"--user=admin:{PW}"], ["curl", f"--user=admin:{MARK}"]),
        (["timeout", "5", "/usr/bin/curl", "--proxy-user", f"d\\u:{PW}"],
         ["timeout", "5", "/usr/bin/curl", "--proxy-user", f"d\\u:{MARK}"]),
        (["C:\\tools\\curl.exe", "-u", f"a:{PW}"], ["C:\\tools\\curl.exe", "-u", f"a:{MARK}"]),
        (["mysql", "-h", "db", f"-p{PW}"], ["mysql", "-h", "db", f"-p{MARK}"]),
        (["/usr/local/mysql/bin/mariadb-dump", f"-p{PW}"],
         ["/usr/local/mysql/bin/mariadb-dump", f"-p{MARK}"]),
    ],
)
def test_the_password_of_curl_and_mysql_is_masked(
    argv: list[str], masked: list[str]
) -> None:
    assert mask_secret_flag_values(argv) == masked


@pytest.mark.parametrize(
    "argv",
    [
        ["find", "/var/lib/mysql", "-print"],
        ["find", "mysql", "-print0"],
        ["cp", "-r", "/etc/mysql", "-preserve"],
        ["mysql", "-P", "3306", "-p", "shop"],
        ["docker", "run", "mysql", "-p3306:3306"],
        ["docker", "run", "-u", "root:wheel", "img"],
        ["curl", "-u", "1000:1000"],
        ["curl", "-u", "alice"],
        ["curl", "-u", "$USER:$PASS"],
        ["curl", "-u", "alice:${PASS}"],
        ["curl", "-HAuthority:u:value", "x"],
    ],
)
def test_other_arguments_of_that_shape_stay(argv: list[str]) -> None:
    assert mask_secret_flag_values(argv) == argv


@pytest.mark.parametrize(
    ("argv", "masked"),
    [
        (["curl", "-b", f"sid={PW}", "x"], ["curl", "-b", MARK, "x"]),
        (["curl", f"-sSbtheme=1; sid={PW}"], ["curl", f"-sSb{MARK}"]),
        (["curl", "--cookie", f"sid={PW}"], ["curl", "--cookie", MARK]),
        (["curl", f"--cookie=sid={PW}"], ["curl", f"--cookie={MARK}"]),
        (["sshpass", "-p", PW, "ssh", "h"], ["sshpass", "-p", MARK, "ssh", "h"]),
        (["sshpass", f"-p{PW}", "ssh", "h"], ["sshpass", f"-p{MARK}", "ssh", "h"]),
        (["/usr/bin/sshpass", "-f", "x", "-p", PW], ["/usr/bin/sshpass", "-f", "x", "-p", MARK]),
    ],
)
def test_the_cookies_of_curl_and_the_password_of_sshpass_are_masked(
    argv: list[str], masked: list[str]
) -> None:
    assert mask_secret_flag_values(argv) == masked


@pytest.mark.parametrize(
    "argv",
    [
        ["curl", "-b", "cookies.txt"],
        ["curl", "-b", "theme=dark"],
        ["ssh", "-p", "2222"],
        ["sshpass", "-e", "ssh", "-p", "2222", "h"],
        ["sshpass", "-e", "ssh", "-p2222", "h"],
        ["sshpass", "-f", "/run/secrets/pw", "ssh", "-p", "2222"],
    ],
)
def test_a_cookie_file_and_the_port_of_ssh_stay(argv: list[str]) -> None:
    assert mask_secret_flag_values(argv) == argv
