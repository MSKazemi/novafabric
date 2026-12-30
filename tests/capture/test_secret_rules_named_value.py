"""``named-secret-value``: a value of unknown shape directly after a secret's name.

Fake keys are built from two pieces: push protection scans the public mirror's bytes.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from novafabric.capture._tool_codec import redacted_arguments_digest
from novafabric.capture.secrets import (
    _RULES,
    SecretScannerV0,
    redact_json_strings,
    redact_secrets_in_text,
    scan_text_rule_ids,
)
from novafabric.eval.inspect_interop import import_inspect_data

KEY = "nova_test" + "_sk_1234567890_should_be_redacted"
PASSWORD = "hunter2" + "Correct!"
MARK = "[REDACTED:named-secret-value]"
GITHUB = "ghp_" + "Ab3dEf6hIj" * 3 + "Kl3mNp"


@pytest.mark.parametrize(
    ("before", "value", "after"),
    [
        ("api_key=", KEY, ""),
        ("API_KEY: ", KEY, " service=ml"),
        ("level=debug api_key=", KEY, " x"),
        ("NOVA_FAKE_API_KEY=", KEY, "\n"),
        ("api key: ", KEY, ""),
        ("secret=", PASSWORD, ""),
        ("password=", PASSWORD, ""),
        ("DB_PASSWORD = ", PASSWORD, ""),
        ('client_secret="', PASSWORD, '"'),
        ("token = '", PASSWORD, "'"),
        ("host=db user=admin password=", PASSWORD, " port=1"),
        ("AccessKey=", "Ab3/dEf6+Ij9" + "Kl==", ";x"),
        ("async_token=", PASSWORD, ""),
        ("a=1&oauth_token_secret=", "hdhd0244" + "k9j7ao03", "&b"),
    ],
)
def test_the_value_after_a_secret_name_is_masked(before: str, value: str, after: str) -> None:
    assert redact_secrets_in_text(before + value + after) == before + MARK + after
    assert scan_text_rule_ids(before + value + after) == ["named-secret-value"]


@pytest.mark.parametrize(
    "text",
    [
        "token=None", "max_tokens: 100", "password=args.password", "password=args.password2()",
        "token = oauth2_id_token.fetch_id_token(request)", "secret_key = s3_connection",
        "token=make_token12(x)", "password=os.environ['DB1_PASSWORD']",
        "token=<your-token-1234>", "token=${TOKEN_1234}", "password=$DB1_PASSWORD",
        "api_key=your-api-key-1234", "api_key=xxxxxxxx1234", "password=********1",
        "token: sha256:0123456789abcdef", "secret: md5-0123456789abcdef",
        "secret=vault:kv/data/db1", "token=env:DB1_TOKEN", "token=https://h.example/oauth2/token",
        "secret=/run/secrets/db1", "arn:aws:secretsmanager:*:*:secret:aws/ssm/3p1",
        "next_token=tok12345678", '"x" nextPageToken: tok12345678', "Next page token: tok12345678",
        "continuation_token='tok_hop1'", "existingSecret=nova-pg-1",
        "password=hunter2", "password=correcthorsebattery", "token: 123456789012",
        '{"signing_key": "' + PASSWORD + '"}', "password=[REDACTED:github-token]",
        "tokenizer=bert12345", "the token expires in 3600s", "secretary: room12345",
    ],
)
def test_what_is_no_secret_stays_readable(text: str) -> None:
    assert redact_secrets_in_text(text) == text
    assert "named-secret-value" not in scan_text_rule_ids(text)


@pytest.mark.parametrize(
    "before",
    [
        "password:" + " " * 8, "password" + " " * 8 + "= ", "password =" + " " * 8,
        "password:" + " \t" * 4, "password:\\t", "password:" + " " * 64,
        "password" + " " * 8 + "=> '", "password:" + " " * 8 + '"',
        '"password":' + " " * 8 + '"', '"api_key":' + " " * 8 + '"',
        '"client_secret":' + " " * 8 + '"',
    ],
)
def test_a_value_aligned_with_spaces_or_tabs_is_masked(before: str) -> None:
    after = before[-1] if before[-1] in "'\"" else ""
    if before.startswith('"'):
        after += "}"
    masked = redact_secrets_in_text(before + PASSWORD + after)
    assert PASSWORD not in masked
    assert masked.startswith(before + "[REDACTED:") and masked.endswith(after)


@pytest.mark.parametrize(
    "text",
    ["password:" + " " * 65 + PASSWORD, "password:\n  " + PASSWORD],
)
def test_the_spacing_after_a_name_is_bounded_to_its_line(text: str) -> None:
    """Documented limits: more than 64 spaces or tabs, or a value on the next line."""
    assert redact_secrets_in_text(text) == text


ARROWS = ["=>", "->", "==>", ":=", "==", "===", r"=\u003e", r"=\\u003E", "-&gt;", "=&gt;"]


@pytest.mark.parametrize("arrow", ARROWS)
@pytest.mark.parametrize(
    ("before", "after"),
    [
        ("password {} ", " x"), ("db_password {} ", ", x"), (':password {} "', '", :n'),
        ('password{}"', '"'), ("'api_key' {} '", "'"), ('[\'token\'] {} "', '"'),
        ('{{\\"password\\"{}\\"', '\\"}'), ("client_secret\t{}\t'", "'"),
        (r"client_secret\t{}\t'", "'"),
    ],
)
def test_the_value_after_an_arrow_is_masked(before: str, after: str, arrow: str) -> None:
    before = before.format(arrow)
    text = before + PASSWORD + after
    assert redact_secrets_in_text(text) == before + MARK + after
    assert scan_text_rule_ids(text) == ["named-secret-value"]
    _assert_a_stored_line_agrees(text)


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ("    [password] => ", "\n"),  # print_r
        ('["password"]=> string(15) "', '" }'), ('["password"]=>\n  string(15) "', '"\n}'),
        ('["password"]=>\r\n\t string(15) "', '"'), (r'[\"password\"]=>\n  string(15) \"', r'\"'),
        ("'password' => string '", "' (length=15)"),  # xdebug
        ("'password' => string(15) \"", '"'),
    ],
)
def test_the_value_in_a_php_dump_is_masked(before: str, after: str) -> None:
    assert redact_secrets_in_text(before + PASSWORD + after) == before + MARK + after
    _assert_a_stored_line_agrees(before + PASSWORD + after)


def test_a_php_dump_names_a_word_in_brackets_as_a_key() -> None:
    assert redact_secrets_in_text("[password] => correct_horse1") == f"[password] => {MARK}"


@pytest.mark.parametrize(
    "text",
    [
        "token->value12345", "$token->user2name", "tiktoken==0.12.0rc1", "token == v1.12.0rc1",
        "token => token.id12345", "token => verify_token2(token)", "secret == other_secret_2",
        "password == args.password2", "token => { return token12345 }", "next_token => tok12345678",
        "token -> https://h.example/oauth2/token", "password => hunter2", "token == None",
        'password => "your-password-1"', "secret := vault:kv/data/db1", "token != abc12345678",
        "existingSecret => nova-pg-1", 'password => string(9) "correctho"', "<!-- token --> abc12345",
        '["token", "=> abc12345678"]', "secret/token => abc12345678",
    ],
)
def test_what_is_no_secret_after_an_arrow_stays_readable(text: str) -> None:
    assert redact_secrets_in_text(text) == text


@pytest.mark.parametrize("arrow", ["=>", "->", ":=", "=="])
def test_a_value_after_an_arrow_does_not_take_the_next_name(arrow: str) -> None:
    """Masked together with the first value, the name would leave its own value in clear."""
    for separator in (' = "', ': "', ": ", ' : "'):
        text = f"password {arrow} abcd1234token{separator}{PASSWORD}"
        assert PASSWORD not in redact_secrets_in_text(text)
        _assert_a_stored_line_agrees(text)


def _assert_a_stored_line_agrees(text: str) -> None:
    line = redact_secrets_in_text(json.dumps({"v": text}))
    assert json.loads(line) == redact_json_strings({"v": text})


def test_a_rule_that_knows_the_value_names_it(tmp_path: Path) -> None:
    token = "ghp_" + "Ab3dEf6hIj" * 3 + "Kl3mNp"
    text = f"token={token}"
    assert redact_secrets_in_text(text) == "token=[REDACTED:github-token]"
    assert scan_text_rule_ids(text) == ["github-token"]
    (tmp_path / "outputs").mkdir()
    out = tmp_path / "outputs" / "stdout.txt"
    out.write_text(f"{text}\nsecret={KEY}\n")
    proof = SecretScannerV0(capsule_dir=tmp_path, run_id="01TEST").scan_and_redact()
    assert [f["rule_id"] for f in proof["findings"]] == ["github-token", "named-secret-value"]
    assert out.read_text() == f"token=[REDACTED:github-token]\nsecret={MARK}\n"


def test_the_part_before_a_known_key_is_masked_and_reported() -> None:
    token = "ghp_" + "Ab3dEf6hIj" * 3 + "Kl3mNp"
    text = f"token=abcd1234-{token}"
    assert redact_secrets_in_text(text) == f"token={MARK}[REDACTED:github-token]"
    assert scan_text_rule_ids(text) == ["github-token", "named-secret-value"]


@pytest.mark.parametrize(
    "value",
    [f"password={PASSWORD} x", f'password="{PASSWORD}" x', {"password": PASSWORD}, ["token", KEY]],
)
def test_a_stored_line_and_its_structure_are_masked_alike(value: object) -> None:
    """Digests are taken over the masked structure, and the line is what is stored."""
    for separators in ((",", ":"), (", ", ": ")):
        line = redact_secrets_in_text(json.dumps({"v": value}, separators=separators))
        assert json.loads(line) == redact_json_strings({"v": value})


@pytest.mark.parametrize("name", ["token:", "X-Api-Key:", "password: ", "DB_PASSWORD:"])
def test_a_value_after_a_name_with_a_colon_is_masked_in_a_structure(name: str) -> None:
    """The digests of tool arguments and MCP payloads, and what an import keeps."""
    assert redact_json_strings({name: PASSWORD}) == {name: MARK}
    assert redact_json_strings(["-H", name, PASSWORD]) == ["-H", name, MARK]
    assert redacted_arguments_digest({name: PASSWORD}) == redacted_arguments_digest({name: KEY})


def test_a_value_after_a_name_with_a_colon_is_masked_in_the_manifest(tmp_path: Path) -> None:
    manifest = {
        "command": ["curl", "-H", "X-Api-Key:", PASSWORD],
        "labels": {"token:": PASSWORD},
        "env": ["API_TOKEN:", GITHUB],
    }
    scanner = SecretScannerV0(capsule_dir=tmp_path, run_id="01TEST")
    redacted, _target, _findings = scanner.redact_manifest(manifest)
    assert redacted == {
        "command": ["curl", "-H", "X-Api-Key:", MARK],
        "labels": {"token:": MARK},
        "env": ["API_TOKEN:", "[REDACTED:github-token]"],
    }


def test_a_value_after_a_name_with_a_colon_is_masked_in_an_import() -> None:
    log = json.loads((Path(__file__).parent.parent / "fixtures/inspect_log_valid.json").read_text())
    log["eval"]["config"] = {"X-Api-Key:": PASSWORD, "header": ["token:", PASSWORD]}
    imported = import_inspect_data(log, "log.json").model_dump_json()
    assert "X-Api-Key:" in imported and PASSWORD not in imported


@pytest.mark.parametrize("known", [GITHUB, "Ab3dEf6hIj" * 3 + "Kl"], ids=["prefix", "shape only"])
def test_the_rest_of_a_value_that_starts_like_a_key_is_masked_in_a_structure(known: str) -> None:
    text = f"password={known}!{PASSWORD} x"
    assert redact_json_strings({"cmd": text}) == {"cmd": f"password={MARK} x"}
    # Only punctuation is left: the rule that knows the key names it, as in a stored line.
    masked = str(redact_json_strings({"cmd": f"password={known}. x"})["cmd"])
    assert masked == redact_secrets_in_text(f"password={known}. x") and MARK not in masked


@pytest.mark.parametrize("escape", ["\x1b[0m", "\x1b[0m\x1b[1m", "\x1b[K"])
@pytest.mark.parametrize("name", ["GITHUB_TOKEN=", "client_secret: ", "DB_PASSWORD = "])
def test_a_colour_code_between_a_key_and_the_next_name(escape: str, name: str) -> None:
    """The key's match runs on over the code into the name, which then anchors nothing."""
    text = f'API_KEY={GITHUB}{escape}{name}"{PASSWORD}" x'
    nested = {"s": json.dumps({"out": text})}
    for masked in (
        redact_secrets_in_text(text), redact_secrets_in_text(json.dumps({"out": text})),
        json.dumps(redact_json_strings({"out": text})), json.dumps(redact_json_strings(nested)),
    ):
        assert PASSWORD not in masked and GITHUB not in masked
        assert MARK in masked


def test_a_split_key_after_a_taken_name_is_masked_whole() -> None:
    split = GITHUB[:12] + "\x1b[1m" + GITHUB[12:]
    text = f'password={GITHUB}client_secret="{split}" x'
    for masked in (redact_secrets_in_text(text), str(redact_json_strings({"o": text}))):
        assert GITHUB[:12] not in masked and GITHUB[12:] not in masked


def test_a_binary_with_a_named_value_is_kept(tmp_path: Path) -> None:
    (tmp_path / "outputs").mkdir()
    blob = tmp_path / "outputs" / "blob.bin"
    data = b"\x00\x01\x02" * 50 + f"token={KEY}".encode() + b"\x00" * 50
    blob.write_bytes(data)
    SecretScannerV0(capsule_dir=tmp_path, run_id="01TEST").scan_and_redact()
    assert blob.read_bytes() == data


@pytest.mark.parametrize(
    "unit",
    [
        "token=", "password:", "token=a1b2c3d4(", "a", "secret=a.", "token = a_b.", "api key ",
        "password==", "token => ", "token->", ":token:=a1", "password => a1b2c3d4", "[token]=>\\n  ",
        "token==a1b2c3d4token==", "token => a_b.", "token => string(12) ",
        "token:" + " " * 70, "token" + "\\t" * 40, "secret" + " " * 60 + "=",
    ],
)
def test_a_5_mb_line_takes_linear_time(unit: str) -> None:
    pattern = _RULES[-1]["pattern"]
    assert _RULES[-1]["id"] == "named-secret-value"

    def cpu(size: int) -> float:
        text = (unit * (size // len(unit) + 1))[:size]
        start = time.process_time()
        for _ in pattern.finditer(text):
            pass
        return time.process_time() - start

    small, large = cpu(1_250_000), cpu(5_000_000)
    assert large < 30
    assert large <= 12 * max(small, 0.05), (small, large)


@pytest.mark.parametrize("unit", [GITHUB + "password=", GITHUB + "\x1b[0mapi_key="])
def test_keys_that_run_on_into_names_take_linear_time(unit: str) -> None:
    def cpu(size: int) -> float:
        text = (unit * (size // len(unit) + 1))[:size]
        start = time.process_time()
        redact_json_strings({"cmd": text})
        return time.process_time() - start

    small, large = cpu(100_000), cpu(400_000)
    assert large < 30
    assert large <= 12 * max(small, 0.05), (small, large)


def test_a_value_in_a_5_mb_line_is_masked() -> None:
    line = "x " * 1_250_000 + "api_key=" + KEY + " y" * 1_250_000
    start = time.process_time()
    match = _RULES[-1]["pattern"].search(line)
    assert match is not None and match.group(1) == KEY
    assert time.process_time() - start < 10
