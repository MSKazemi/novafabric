"""A secret key's value in a JSON argument never reaches a capsule.

``agent '{"password": "..."}'``: which keys are secret is decided as for flags
(``--password``). Every value here is synthetic.
"""
from __future__ import annotations

import json
import shlex
import sys
import time
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from novafabric.capture import secrets
from novafabric.capture.orchestrator import CaptureOrchestrator
from novafabric.capture.secrets import (
    SecretScannerV0,
    mask_flag_values_in_text,
    mask_secret_flag_values,
)
from novafabric.cli.main import app
from novafabric.replay._replayability import not_reexecutable_reason

MARK = "[REDACTED:secret-flag-value]"
PW = "synthetic-pw-NOT-REAL"


def _masked(argument: str) -> str:
    tool, kept = mask_secret_flag_values(["tool", argument])
    assert tool == "tool"
    return kept


@pytest.mark.parametrize("key", [
    "password", "db_password", "passwd", "passphrase", "token", "access_token", "api_key",
    "apiKey", "api-key", "secret", "client_secret", "SecretAccessKey", "OPENAI_API_KEY",
    "p\\u0061ssword",
])
def test_the_value_of_a_secret_key_is_masked(key: str) -> None:
    assert _masked(f'{{"{key}": "{PW}"}}') == f'{{"{key}": "{MARK}"}}'


@pytest.mark.parametrize(("typed", "recorded"), [
    # Only the value changes: spacing, order, escapes and a repeated key stay.
    (f'{{ "b":1.50,"password" :\n"{PW}" , "a":"\\u00e9/\\/"}}',
     f'{{ "b":1.50,"password" :\n"{MARK}" , "a":"\\u00e9/\\/"}}'),
    (f'{{"token":"{PW}","token":"{PW}2"}}', f'{{"token":"{MARK}","token":"{MARK}"}}'),
    (f'[1, {{"db": {{"x": [{{"password": "{PW}"}}, "k"]}}}}]',
     f'[1, {{"db": {{"x": [{{"password": "{MARK}"}}, "k"]}}}}]'),
    ('{"password": "a\\"}, b", "n": 1}', f'{{"password": "{MARK}", "n": 1}}'),
    ('{"password": 12345, "n": 1}', f'{{"password": "{MARK}", "n": 1}}'),
    # What is under a secret key is masked as one value.
    (f'{{"secret": {{"a": ["{PW}", {{}}]}}, "n": [2]}}', f'{{"secret": "{MARK}", "n": [2]}}'),
    (f'{{"api_key": ["{PW}", "x"], "user": "u"}}', f'{{"api_key": "{MARK}", "user": "u"}}'),
])
def test_everything_but_the_value_stays_as_typed(typed: str, recorded: str) -> None:
    assert _masked(typed) == recorded
    json.loads(recorded)
    assert _masked(recorded) == recorded  # a second pass changes nothing


@pytest.mark.parametrize("argument", [
    '{"user": "u", "note": "the password is in the vault"}',
    '{"max_tokens": 5, "tokenizer": "t", "pad_token": "[PAD]", "password_file": "/run/pw"}',
    '{"password": null, "token": false, "secret": "", "api_key": {}, "passwd": []}',
    '["password", "token"]', "[]", "{}", "[", "{ echo a; }", "[ -f x ]",
    "{ TOKEN=$T run; }", "{'user': 'u',}", "[INST] the password: none", "[REDACTED:github-token]", '"password"', "password", "",
])
def test_other_arguments_are_left_alone(argument: str) -> None:
    assert _masked(argument) == argument


@pytest.mark.parametrize("before", [
    "--config=", "-c=", "--max-tokens=", " ", "\n", " \t\r\n ", "--config= \n",
])
def test_json_after_a_flag_name_or_white_space_is_read(before: str) -> None:
    typed = f'{before}{{ "db": [{{"password": "{PW}"}}], "user": "u" }}\n'
    assert _masked(typed) == typed.replace(PW, MARK)
    assert _masked(typed.replace(PW, MARK)) == typed.replace(PW, MARK)


@pytest.mark.parametrize("argument", [
    '--config={"user": "u", "password": null}', "--config={'user': 'x'}", "--config={", "--x=[1]",
    " {", "\n", " ", "--config=", "--={}", "-", "--note=see {\"password\": \"x\"}",
])
def test_the_same_forms_without_a_secret_are_left_alone(argument: str) -> None:
    assert _masked(argument) == argument


def test_a_secret_flag_name_still_masks_all_of_its_value() -> None:
    assert _masked(f'--token={{"user": "{PW}"}}') == f"--token={MARK}"
    assert mask_secret_flag_values(["t", "--token", f' {{"user": "{PW}"}}']) == [
        "t", "--token", MARK]


@pytest.mark.parametrize("argv", [
    ["tool", json.dumps({"config": json.dumps({"password": PW})})],
    ["tool", f'config={{"password": "{PW}"}}'],
    ["sh", "-c", f"tool '{{\"password\": \"{PW}\"}}'"],
    ["tool", f"{{password={PW}}}"],
    ["tool", f"[('password', '{PW}')]"],
    ["tool", f"{{`password`: `{PW}`}}"],
    ["tool", f'{{"password" /* x */: "{PW}"}}'],
])
def test_documented_limits(argv: list[str]) -> None:
    """Not read as JSON: in a JSON string, after a name with no dash, in a shell line.
    Not seen as almost JSON: another sign or a comment between the name and its value."""
    assert mask_secret_flag_values(argv) == argv


def test_a_json_argument_after_a_flag() -> None:
    config = f'{{"password": "{PW}"}}'
    assert mask_secret_flag_values(["t", "-c", config]) == [
        "t", "-c", f'{{"password": "{MARK}"}}']
    assert mask_secret_flag_values(["t", "--token", config]) == ["t", "--token", MARK]
    # Still a shell command line, though it starts like a list.
    assert mask_secret_flag_values(["sh", "-c", f"[ -f x ] && t --password {PW}"]) == [
        "sh", "-c", f"[ -f x ] && t --password {MARK}"]


def test_only_a_brace_or_bracket_starts_a_parse(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(text: str) -> Any:
        raise AssertionError(f"parsed {text!r}")

    monkeypatch.setattr(secrets, "_loads_lenient", refuse)
    argv = ["python", "agent.py", "--note", 'say {"password": "x"}', "a=[1]", '"x"', "12", "",
            "--n=1", "--note=a {}", " x", "\n"]
    assert mask_secret_flag_values(argv) == argv
    for argument in ("{}", " []", "--config={}"):
        with pytest.raises(AssertionError, match="parsed"):
            mask_secret_flag_values([argument])


@pytest.mark.parametrize("before", [
    "", "\ufeff", " \ufeff ", "--config=\ufeff", "\u00a0", "\u200b", "\n\u200b\u00a0", "\v\f",
])
@pytest.mark.parametrize("value", ["line 1\nline 2", "tab\there", "nul\x00\x1b"])
def test_control_characters_and_a_byte_order_mark_are_read(before: str, value: str) -> None:
    """A key of several lines that was pasted into a string."""
    typed = f'{before}{{"password": "{value}", "a\n": {{"token": ["{value}"]}}, "u": 1}}'
    assert _masked(typed) == f'{before}{{"password": "{MARK}", "a\n": {{"token": "{MARK}"}}, "u": 1}}'
    out = mask_flag_values_in_text(f"no key {value}!", ["t", typed])
    assert out == f"no key {MARK}!"


@pytest.mark.parametrize("argument", [
    f'{{"password": "{PW}",}}', f'{{"a": 1}} {{"password": "{PW}"}}', f'{{"password": "{PW}"}} rest',
    f"{{'n': None, 'db_password': '{PW}'}}", f"{{password: {PW}}}", f"{{n: 1, token : {PW}}}",
    f'{{\\"password\\": \\"{PW}\\"}}', f"{{'p\\x61ssword': '{PW}'}}", f'{{"p\\u0061ssword": "{PW}",}}',
    f'{{"password": "{PW}"', f'[{{"api_key" : "{PW}"}}, ...]',
    f'{{"password" => "{PW}"}}', f"{{:n => 1, password => '{PW}'}}",
])
def test_what_strict_json_refuses_is_masked_whole_if_it_names_a_secret(argument: str) -> None:
    assert _masked(argument) == MARK
    assert _masked(f"--config={argument}") == f"--config={MARK}"
    assert _masked(f"\n{argument}") == MARK


def test_an_argument_that_cannot_be_checked_is_masked_whole(
    monkeypatch: pytest.MonkeyPatch
) -> None:
    deep = '{"a":' * 600 + f'{{"password": "{PW}"}}' + "}" * 600
    assert _masked(deep) == MARK
    assert _masked("[" * 100_000) == MARK
    assert _masked("\n" + deep) == MARK
    assert _masked("--config=" + deep) == "--config=" + MARK  # the name stays readable
    assert _masked(f'{{"password": "{PW}", "n": {"9" * 5000}}}') == MARK
    fits = '{"a":' * 500 + f'{{"password": "{PW}"}}' + "}" * 500
    assert _masked(fits) == fits.replace(PW, MARK)
    monkeypatch.setattr(secrets, "_SCAN_PIECE_CHARS", 40)
    assert _masked(f'{{"password": "{PW}", "n": "{"x" * 40}"}}') == MARK


def test_the_time_grows_with_the_size_and_not_faster() -> None:
    """128 KiB is the longest argument Linux passes to a program."""
    def seconds(size: int, part: str) -> float:
        argument = "[" + ",".join([part] * (size // (len(part) + 1))) + "]"
        # best of three: in a long-lived test worker one full garbage collection can cost more than the work
        measured = []
        for _ in range(3):
            began = time.process_time()
            mask_secret_flag_values(["tool", argument])
            measured.append(time.process_time() - began)
        return min(measured)

    for part in ('{"password":"x"}', '{"a":"\\\\"}', '"' + "a" * 60 + '"', "[[]]"):
        small, large = seconds(16 << 10, part), seconds(128 << 10, part)
        assert large < 24 * small + 0.5, part


def test_a_token_the_pack_knows_keeps_its_rule_and_the_finding_is_recorded(
    tmp_path: Path
) -> None:
    token = "ghp_" + "NOTAREAL0token1value2for3tests4only5"
    argument = json.dumps({"token": token, "password": PW})
    manifest = {"command": ["t", argument], "facets": {"x": {"argv": ["p", argument]}}}
    scanner = SecretScannerV0(capsule_dir=tmp_path, run_id="01HX0000000000000000000000")
    redacted, target, findings = scanner.redact_manifest(manifest)
    wanted = json.dumps({"token": "[REDACTED:github-token]", "password": MARK})
    assert redacted["command"][1] == redacted["facets"]["x"]["argv"][1] == wanted
    assert sorted(f["rule_id"] for f in findings) == [
        "github-token", "github-token", "secret-flag-value", "secret-flag-value"]
    assert target["findings_count"] == 4
    assert manifest["command"][1] == argument  # the input is not mutated
    again, _, none = scanner.redact_manifest(redacted)
    assert again == redacted and none == []


@pytest.mark.parametrize("before", ["", "--config=", " \n", "--config= "])
@pytest.mark.parametrize("value", [PW, "1", "a$b'c", "é\\/"])
def test_an_error_text_that_quotes_the_command_holds_no_value(value: str, before: str) -> None:
    argument = f'{before}{{"password": {json.dumps(value)}, "user": "u"}}'
    kept = f'{before}{{"password": "{MARK}", "user": "u"}}'
    for quote in (str, shlex.quote, json.dumps):
        for typed in (argument, argument.replace("$", "$$")):
            text = f"rejected: tool {quote(typed)} at line 1"
            assert mask_flag_values_in_text(text, ["tool", argument]) == (
                f"rejected: tool {quote(kept)} at line 1")


@pytest.mark.parametrize("shown", [
    "--config='{}'", '--config "{}"', "bad value: {}", "--config={}",
])
def test_an_error_text_may_quote_only_the_json(shown: str) -> None:
    body = '{"password": "1", "user": "u"}'
    kept = body.replace('"1"', f'"{MARK}"')
    for argument in (f"--config={body}", f" {body}\n", f"--config=\n{body}"):
        assert mask_flag_values_in_text(
            shown.replace("{}", body), ["tool", argument]) == shown.replace("{}", kept)
    # After --token the argument is one value, whatever it looks like.
    assert mask_flag_values_in_text(body, ["t", "--token", f"-x={body}"]) == MARK


def test_a_captured_run_holds_no_value_and_is_not_re_run(tmp_path: Path) -> None:
    got = tmp_path / "got"
    argument = json.dumps({"db": {"password": PW}, "user": "u"})
    program = "import sys; open(sys.argv[1], 'w').write(sys.argv[2])"
    capsule = CaptureOrchestrator(base_dir=tmp_path / "runs").run(
        command=[sys.executable, "-c", program, str(got), argument]).capsule_dir
    assert got.read_text(encoding="utf-8") == argument  # the program gets the real value
    files = [p for p in (tmp_path / "runs").rglob("*") if p.is_file()]
    assert files and [p.name for p in files if PW.encode() in p.read_bytes()] == []

    manifest = yaml.safe_load((capsule / "capsule.yaml").read_text(encoding="utf-8"))
    assert manifest["command"][-1] == json.dumps({"db": {"password": MARK}, "user": "u"})
    assert "argv_redacted" in str(not_reexecutable_reason(manifest))
    assert CliRunner().invoke(app, ["validate", str(capsule)]).exit_code == 0


def test_nova_capture_keeps_no_value_in_any_file_or_message(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The whole command, with a batch system that refuses the job and quotes it back."""
    tools, sent = tmp_path / "tools", tmp_path / "sent"
    tools.mkdir()
    for name, body in (
        ("qsub", f'[ "$1" = --version ] && exit 0\n'
                 f"cat > {sent}; echo 'qsub: refused:' >&2; cat {sent} >&2; exit 1"),
        ("qstat", "exit 0"), ("qdel", "exit 0"),
    ):
        (tools / name).write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
        (tools / name).chmod(0o755)
    monkeypatch.setenv("PATH", f"{tools}:/usr/bin:/bin")
    data = f'{{"db": {{"password": "{PW}"}}, "user": "u"}}'
    arguments = [data, f"--config={data}", f"\n {data}"]
    done = CliRunner().invoke(app, [
        "capture", "--runner", "pbs", "--output-dir", str(tmp_path / "runs"),
        "--", "agent", *arguments])
    assert done.exit_code != 0
    assert sent.read_text(encoding="utf-8").count(PW) == 3  # the job has the real values
    assert PW not in done.output

    files = {p.name: p.read_bytes() for p in (tmp_path / "runs").rglob("*") if p.is_file()}
    assert [name for name, content in files.items() if PW.encode() in content] == []
    kept = [argument.replace(PW, MARK) for argument in arguments]
    manifest = yaml.safe_load(files["capsule.yaml"])
    assert manifest["command"] == ["agent", *kept]
    assert manifest["error"]["type"] == "WorkloadNotStarted"
    spans = [json.loads(line) for line in files["trace.jsonl"].splitlines()]
    assert json.dumps(kept[1])[1:-1] in json.dumps(spans)
    refused = [content for name, content in files.items()
               if b"qsub: refused:" in content and name != "trace.jsonl"]
    assert refused and all(content.count(MARK.encode()) >= 3 for content in refused)
