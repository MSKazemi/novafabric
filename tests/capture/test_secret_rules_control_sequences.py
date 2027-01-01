"""The secret rules see through terminal control sequences.

``capture/_control_sequences.py`` lists the forms that are and are not covered.

Coloured and cursor-driven output puts escape sequences before, after and inside
a token. Each sample below marked with a tool name is output of that tool, with a
synthetic credential. A redacted text must no longer show any part of the value,
and every character outside the value and its interior sequences must survive.
"""

from __future__ import annotations

import ast
import io
import json
import random
import re
import signal
import string
import time
from pathlib import Path

import pytest
import yaml
from rich.console import Console

from novafabric.capture.secrets import (
    SecretScannerV0,
    redact_json_strings,
    redact_record_line,
    redact_secrets_in_text,
    scan_text_rule_ids,
)

RUN_ID = "01HXAY7M5JZ8R7K4P9DPBYK2WX"

AKIA = "AKIA" + "QZ7XK2M4PZT3W6RN"
GH = "ghp" + "_" + "Ab3dEf6hIj" * 3 + "Kl3mNp"
ALNUM40 = "Zq7Rt9Lm2Nb4Vc6Xz8Qw1Er3Ty5Ui0OpAs2Df4Gh"
ALNUM32 = ALNUM40[:32]
HEX64 = "3fa9c1d27b8e4a6f" * 4
AWS_SECRET = ("Ab3dEf6hIj/+" * 4)[:40]
ANT = "sk-ant-api03-Synth-20261214-Zz9yXx8wVv7uUt6sSr5qQp4oNn3mLk2jJh1gGf"
PASSWORD = "Hunter-2024-Pass"
NVFK = "nvfk_abcd1234_Synth-123456-7890-abcdefghijklmnopqrstuv"
PCSK = "pcsk_" + ALNUM40 + "-12345678-tail"

_STRIP = re.compile(
    r"\x1b[\]P^_X][^\x07\x1b]*(?:\x07|\x1b\\)|(?:\x1b\[|\x9b)[0-?]*[ -/]*[@-~]"
    r"|\x1b[ -/]*[0-~]|[\x07\x0e\x0f]"
)


def _visible(text: str) -> str:
    return _STRIP.sub("", text)


def _assert_gone(value: str, redacted: str) -> None:
    visible = _visible(redacted)
    for i in range(len(value) - 7):
        assert value[i : i + 8] not in visible, f"part of the value survives: {redacted!r}"


def _forms(text: str) -> dict[str, tuple[str, object]]:
    """The text as written raw, inside a JSON string, and as ``\\x1b`` text."""
    return {
        "raw": (text, lambda s: s),
        "json": (json.dumps(text), json.loads),
        "json-twice": (json.dumps(json.dumps(text)), lambda s: json.loads(json.loads(s))),
        "x-escaped": (  # as ``repr`` writes it
            text.replace("\\", "\\\\").replace("\x1b", "\\x1b"),
            lambda s: s.replace("\\x1b", "\x1b").replace("\\\\", "\\"),
        ),
    }


# (id, text, value that must not survive, rule id, expected raw redaction)
CASES: list[tuple[str, str, str, str, str]] = [
    (
        "grep-match-before",
        "\x1b[01;31m\x1b[Kvalue \x1b[m\x1b[K" + GH + "\n",
        GH,
        "github-token",
        "\x1b[01;31m\x1b[Kvalue \x1b[m\x1b[K[REDACTED:github-token]\n",
    ),
    (
        "grep-match-inside",
        "value AKIAQZ7XK2\x1b[01;31m\x1b[KM4PZ\x1b[m\x1b[KT3W6RN\n",
        AKIA,
        "aws-access-key-id",
        "value [REDACTED:aws-access-key-id]\n",
    ),
    (
        "rich-highlighter-anthropic",
        "rejected sk-ant-api03-Synth-\x1b[1;36m20261214\x1b[0m-" + ANT[28:] + " end\n",
        ANT,
        "anthropic-api-key",
        "rejected [REDACTED:anthropic-api-key] end\n",
    ),
    (
        "rich-highlighter-url",
        "rejected postgresql:\x1b[35m/\x1b[0m\x1b[35m/\x1b[0m\x1b[95msvc\x1b[0m:Hunter-"
        "\x1b[1;36m2024\x1b[0m-Pass@db.internal:\x1b[1;36m5432\x1b[0m/x end\n",
        PASSWORD,
        "url-password",
        "rejected postgresql:\x1b[35m/\x1b[0m\x1b[35m/\x1b[0m\x1b[95msvc\x1b[0m:"
        "[REDACTED:url-password]@db.internal:\x1b[1;36m5432\x1b[0m/x end\n",
    ),
    (
        "rich-highlighter-aws-secret",
        "rejected \x1b[33maws_secret_access_key\x1b[0m=\x1b[35mAb3dEf6hIj\x1b[0m"
        + AWS_SECRET[10:]
        + " end\n",
        AWS_SECRET,
        "aws-secret-access-key",
        "rejected \x1b[33maws_secret_access_key\x1b[0m=\x1b[35m"
        "[REDACTED:aws-secret-access-key] end\n",
    ),
    (
        "tput-cursor-before",
        "\x1b[1m\x1b[3C" + AKIA + "\x1b(B\x1b[m",
        AKIA,
        "aws-access-key-id",
        "\x1b[1m\x1b[3C[REDACTED:aws-access-key-id]\x1b(B\x1b[m",
    ),
    (
        "tput-erase-and-column-before",
        "Loading\x1b[K\x1b[21G" + GH,
        GH,
        "github-token",
        "Loading\x1b[K\x1b[21G[REDACTED:github-token]",
    ),
    (
        "tput-vt100-shift-in-before",
        "\x1b[m\x0f" + ALNUM40 + "\n",
        ALNUM40,
        "cohere-api-key",
        "\x1b[m\x0f[REDACTED:cohere-api-key]\n",
    ),
    (
        "terminfo-charset-reset-before",
        "\x1b(B" + ALNUM32 + "\x1b(B\x1b[m done",
        ALNUM32,
        "mistral-api-key",
        "\x1b(B[REDACTED:mistral-api-key]\x1b(B\x1b[m done",
    ),
    (
        "ls-hyperlink-before",
        "\x1b]8;;file://host/tmp/a\x07" + GH + "\x1b]8;;\x07\n",
        GH,
        "github-token",
        "\x1b]8;;file://host/tmp/a\x07[REDACTED:github-token]\x1b]8;;\x07\n",
    ),
    (
        "hyperlink-st-inside",
        "key " + GH[:12] + "\x1b]8;;http://h/x\x1b\\" + GH[12:] + " end",
        GH,
        "github-token",
        "key [REDACTED:github-token] end",
    ),
    (
        "cursor-move-joins-a-word-before",
        "id\x1b[5C" + GH[:9] + "\x1b[0m" + GH[9:],
        GH,
        "github-token",
        "id\x1b[5C[REDACTED:github-token]",
    ),
    (
        "cursor-move-joins-a-word-after",
        "key " + AKIA[:9] + "\x1b[1m" + AKIA[9:] + "\x1b[20Gnext",
        AKIA,
        "aws-access-key-id",
        "key [REDACTED:aws-access-key-id]\x1b[20Gnext",
    ),
    (
        "hex-64-inside",
        "key " + HEX64[:20] + "\x1b[1;36m" + HEX64[20:] + "\x1b[0m end",
        HEX64,
        "together-api-key",
        "key [REDACTED:together-api-key]\x1b[0m end",
    ),
    (
        "eight-bit-csi-inside",
        "key " + GH[:20] + "\x9b32m" + GH[20:] + " end",
        GH,
        "github-token",
        "key [REDACTED:github-token] end",
    ),
    (
        "nvfk-inside",
        "rejected nvfk_abcd1234_Synth-\x1b[1;36m123456\x1b[0m-" + NVFK[27:] + " end",
        NVFK,
        "novafabric-api-key",
        "rejected [REDACTED:novafabric-api-key] end",
    ),
    (
        "specific-rule-wins-over-a-fragment",
        "key pcsk_\x1b[1m" + ALNUM40 + "\x1b[0m-12345678-tail end",
        PCSK,
        "pinecone-api-key",
        "key [REDACTED:pinecone-api-key] end",
    ),
]


@pytest.mark.parametrize("case", CASES, ids=[c[0] for c in CASES])
@pytest.mark.parametrize("form", ["raw", "json", "json-twice", "x-escaped"])
def test_value_is_redacted_in_every_form(case: tuple[str, str, str, str, str], form: str) -> None:
    _, text, value, rule_id, expected = case
    written, decode = _forms(text)[form]
    assert rule_id in scan_text_rule_ids(written)
    redacted = redact_secrets_in_text(written)
    decoded = decode(redacted)  # type: ignore[operator]  -- still well-formed
    _assert_gone(value, decoded)
    assert f"[REDACTED:{rule_id}]" in decoded
    if form == "raw":
        assert decoded == expected
    assert redact_secrets_in_text(redacted) == redacted


@pytest.mark.parametrize(
    "text",
    [
        "\x1b[01;31m\x1b[Kmatch\x1b[m\x1b[K in a line with no credential\n",
        "\x1b]8;;http://example.org/a\x07link\x1b]8;;\x07 and \\u001b[0m text",
        "commit \x1b[33m" + "3fa9c1d2" * 5 + "\x1b[m\x1b[K (HEAD)",
        "sha256:\x1b[1;36m" + HEX64[:20] + "\x1b[0m" + HEX64[20:],
        "word\x1b[5Cword\x1b[2K\rprogress 40%\x1b[0m",
        r"C:\extra\x1bin\033\u001b\n end",
    ],
)
def test_text_without_a_secret_is_untouched(text: str) -> None:
    for written in (text, json.dumps(text)):
        if written != json.dumps(text) or not text.startswith("sha256:"):
            assert redact_secrets_in_text(written) == written


def test_only_the_value_changes_in_a_coloured_log() -> None:
    before = "\x1b[32mok\x1b[0m line one\n\x1b[2K"
    after = "\x1b[0m tail \x1b[31mred\x1b[0m\nlast\n"
    text = before + GH[:8] + "\x1b[1m" + GH[8:] + after
    assert redact_secrets_in_text(text) == before + "[REDACTED:github-token]" + after


def test_live_rich_highlighter_output() -> None:
    buffer = io.StringIO()
    console = Console(file=buffer, force_terminal=True, color_system="truecolor", width=400)
    console.print(f"rejected {ANT} and postgresql://svc:{PASSWORD}@db:5432/x", markup=False)
    out = buffer.getvalue()
    assert ANT not in out  # the highlighter did split the key
    redacted = redact_secrets_in_text(out)
    _assert_gone(ANT, redacted)
    _assert_gone(PASSWORD, redacted)


def test_structure_with_a_coloured_traceback() -> None:
    record = {"error": {"traceback_ansi": CASES[2][1]}, "SecretAccessKey": CASES[4][1]}
    value = {"SecretAccessKey": AWS_SECRET[:10] + "\x1b[1m" + AWS_SECRET[10:]}
    clean = redact_json_strings({**record, **value})
    _assert_gone(ANT, clean["error"]["traceback_ansi"])
    assert clean["SecretAccessKey"] == "[REDACTED:aws-secret-access-key]"


def _capsule(tmp_path: Path, files: dict[str, bytes]) -> dict[str, object]:
    for name, data in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    return SecretScannerV0(tmp_path, RUN_ID).scan_and_redact()


def test_capsule_scan_reports_the_original_span(tmp_path: Path) -> None:
    head = "value "
    split = GH[:10] + "\x1b[1;36m" + GH[10:]
    proof = _capsule(tmp_path, {"outputs/stdout.log": (head + split + "\n").encode()})
    assert (tmp_path / "outputs/stdout.log").read_text() == head + "[REDACTED:github-token]\n"
    (finding,) = proof["findings"]  # type: ignore[misc]
    assert finding["byte_offset"] == len(head)
    assert finding["byte_length"] == len(split)
    plain = _capsule(tmp_path / "plain", {"outputs/stdout.log": GH.encode()})
    assert finding["match_hash"] == plain["findings"][0]["match_hash"]  # type: ignore[index]


def test_capsule_stream_and_binary_artifact(tmp_path: Path) -> None:
    line = json.dumps({"stdout": CASES[1][1]}) + "\n"
    binary = b"\x00\x01\x1b[01;31m\x1b[K" + GH[:8].encode() + b"\x1b[1m" + GH[8:].encode()
    proof = _capsule(
        tmp_path, {"tool-calls.jsonl": line.encode(), "outputs/blob.bin": binary}
    )
    _assert_gone(AKIA, json.loads((tmp_path / "tool-calls.jsonl").read_text())["stdout"])
    assert not (tmp_path / "outputs/blob.bin").exists()
    assert proof["findings_count"]["total"] == 2  # type: ignore[index]
    residual = SecretScannerV0(tmp_path, RUN_ID).residual_scan(proof)
    assert residual["residual_check"]["residual_findings"] == 0


def test_large_artifact_with_a_split_value_on_a_window_edge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.capture import secrets as secrets_mod

    monkeypatch.setattr(secrets_mod, "MAX_ARTIFACT_SCAN_BYTES", 1024)
    monkeypatch.setattr(secrets_mod, "_STREAM_WINDOW_BYTES", 4096)
    monkeypatch.setattr(secrets_mod, "_STREAM_OVERLAP_BYTES", 512)
    split = GH[:10] + "\x1b[1;36m" + GH[10:]
    filler = "\x1b[32mok\x1b[0m line\n"
    text = filler * 250 + "x " * 40 + split + "\n" + filler * 600
    for pad in range(0, 60, 7):
        root = tmp_path / str(pad)
        _capsule(root, {"outputs/stdout.log": (" " * pad + text).encode()})
        out = (root / "outputs/stdout.log").read_text()
        assert out == " " * pad + text.replace(split, "[REDACTED:github-token]")


def test_scan_is_linear_on_a_large_escape_heavy_text() -> None:
    chunk = (
        "\x1b[01;31m\x1b[Kab\x1b[m\x1b[K " + "\\u001b[0m" + "x" * 40
        + "\x1b]8;;unterminated " + "\\" * 64 + "\x1b[1;2;3;4;5 " + "\n"
    )
    texts = [
        chunk * 4_000,
        "\\" * 400_000,
        "\x1b]" * 100_000,
        "a\x1b[0m" * 40_000,  # one long run with a boundary at every character
        "a\\\n  " * 40_000,
    ]
    # Rule prefixes joined by removals: every one is a place a match may start.
    for prefix in ("github_pat_", "sk-ant-", "nvfk_abcd1234_", "hf_", "://a:"):
        texts.append((prefix + "\x1b[K") * (200_000 // (len(prefix) + 3)))
    texts.append("github_pat_\x1b[K" * 50_000)  # one class: every start runs to the end
    for text in texts:
        start = time.perf_counter()
        redact_secrets_in_text(text)
        assert time.perf_counter() - start < 30, repr(text[:40])


@pytest.mark.parametrize(
    ("first", "second"),
    [
        (GH, GH[:12] + "\x1b[1m" + GH[12:]),
        ("x" + GH, GH[:12] + "\x1b[1m" + GH[12:]),
        ("hf_" + ALNUM40[:36], "hf_" + ALNUM40[:20] + "\x1b[1m" + ALNUM40[20:36]),
        ("sk-" + ALNUM40[:36], "sk-" + ALNUM40[:12] + "\x1b[1m" + ALNUM40[12:36]),
    ],
    ids=["github", "github-after-a-word", "huggingface", "openai"],
)
def test_two_tokens_joined_by_a_removal(first: str, second: str) -> None:
    redacted = redact_secrets_in_text("a " + first + "\x1b[K" + second + " z")
    # A token glued to a word is a documented miss of its own: set it aside.
    _assert_gone(_visible(second), redacted.replace("x" + GH, ""))
    assert redacted.endswith(" z")


#: rule id -> (context before, value). Every rule of the pack needs one.
_SAMPLES = {
    "novafabric-api-key": ("", "nvfk_abcd1234_" + ALNUM40),
    "novafabric-webhook-secret": ("", "nvwh_abcd1234_" + ALNUM40),
    "anthropic-api-key": ("", ANT),
    "openai-api-key": ("", "sk-proj-" + ALNUM40),
    "huggingface-token": ("", "hf_" + ALNUM40),
    "replicate-api-key": ("", "r8_" + ALNUM40[:37]),
    "langfuse-key": ("", "sk-lf-" + ALNUM40[:36]),
    "langsmith-key": ("", "ls__" + ALNUM40 + "Qw12"),
    "weaviate-api-key": ("", "wcs_" + ALNUM40[:36]),
    "qdrant-api-key": ("", "qdrant_" + ALNUM40[:36]),
    "aws-access-key-id": ("", AKIA),
    "aws-secret-access-key": ("aws_secret_access_key=", AWS_SECRET),
    "github-token": ("", GH),
    "github-fine-grained-pat": ("", "github_pat_" + ALNUM40),
    "cohere-api-key": ("", ALNUM40),
    "together-api-key": ("", HEX64),
    "pinecone-api-key": ("", "pcsk_" + ALNUM40),
    "mistral-api-key": ("", ALNUM32),
    "url-password": ("redis://u:", ALNUM40[:30]),
    "url-token-userinfo": ("https://", ALNUM40[:30]),
    "groq-api-key": ("", "gs" + "k_" + ALNUM40),
    "perplexity-api-key": ("", "pp" + "lx-" + ALNUM40),
    "together-prefixed-key": ("", "tg" + "p_v1_" + ALNUM40 + "a-_"),
    "private-key": ("-----BEGIN " + "PRIVATE KEY-----\n", "MIIEv" + ALNUM40),
    "jwt": ("", "eyJ" + ALNUM40[:12] + ".eyJ" + ALNUM40[12:24] + "." + ALNUM40[:28]),
    "slack-token": ("", "xox" + "b-000000000000-" + ALNUM40[:24]),
    "google-api-key": ("", "AIza" + ALNUM40[:35]),
    "gitlab-token": ("", "glpat" + "-" + ALNUM40[:28]),
    "stripe-live-key": ("", "sk_" + "live_" + ALNUM40[:28]),
    "bearer-token": ("Authorization: Bearer ", "Zx9" + ALNUM40[:28]),
    "url-access-token": ("https://h/cb?access_token=", ALNUM40[:28]),
    "url-credential": ("https://h/cb?api-key=", ALNUM40[:28]),
    "encoded-url-credential": ("https%3A%2F%2Fh%2Fcb%3Fapi-key%3D", ALNUM40[:28]),
    "encoded-url-password": ("redis%3A%2F%2Fu%3A", ALNUM40[:30]),
    "named-secret-value": ("api_key=", ALNUM40[:28]),
    "password-field": ('{"pass' + 'word": "', ALNUM40[:28]),
    "credential-field": ('{"access' + 'Token": "', ALNUM40[:28]),
    "api-key-field": ('{"api' + 'Key": "', ALNUM40[:28]),
    "split-bearer-token": ("Authorization: Bearer ab'", ALNUM40[:28]),
    "split-api-key": ("", "sk" + "-ab'" + ALNUM40[:28]),
    "langsmith-api-key": ("", "lsv2" + "_pt_" + ALNUM40),
    "github-app-installation-token": (
        "", "ghs" + "_123456_eyJ" + ALNUM40[:20] + ".eyJ" + ALNUM40[20:] + "." + ALNUM40[:28]
    ),
    "npm-token": ("", "npm" + "_" + ALNUM40[:36]),
    "pypi-token": ("", "pypi-" + "AgE" + ALNUM40 + ALNUM40[:20]),
    "databricks-token": ("", "da" + "pi" + HEX64[:32]),
    "sendgrid-api-key": ("", "SG" + "." + ALNUM40[:22] + "." + (ALNUM40 * 2)[:43]),
    "google-oauth-client-secret": ("", "GOC" + "SPX-" + ALNUM40[:28]),
    "google-oauth-access-token": ("", "ya29" + "." + ALNUM40),
    "vault-token": ("", "hvs" + "." + ALNUM40),
    "age-secret-key": ("", "AGE-SECRET-" + "KEY-1" + "QPZRY9X8GF2TVDW0S3JN54KHCE6MUA7L" * 2),
    "xai-api-key": ("", "xai" + "-" + ALNUM40 * 2),
    "openai-userless-key": ("", "sk-" + "None-" + ALNUM40),
    "basic-auth-header": ("Authorization: Basic ", "dXNlcjpwYXNzd29yZA" + ALNUM40[:14]),
    "cookie-header": ("Cookie: sid=", ALNUM40[:28]),
    "telegram-bot-token": ("https://api.telegram.org/bot", "123456789:" + ALNUM40[:35]),
    "webhook-url-secret": ("https://hooks.slack.com/services/", "T000/B000/" + ALNUM40[:24]),
    "curl-user-password": ("curl -u alice:", ALNUM40[:28]),
    "curl-cookie": ("curl -b sid=", ALNUM40[:28]),
    "cookie-jar": ("cookies={'session': '", ALNUM40[:28]),
    "sshpass-password": ("sshpass -p ", ALNUM40[:28]),
    "mysql-password": ("mysql -h db -p", ALNUM40[:28]),
    "pgpass-line": ("localhost:5432:db:alice:", ALNUM40[:28]),
    "env-secret-value": ("DB_PASS=", ALNUM40[:28]),
    "docker-auth": ('{"au' + 'th": "', "dXNlcjpwYXNzd29yZGFiY2RlZmdo"),
    "npmrc-auth": ("//r.example/:_au" + "th=", ALNUM40[:28]),
}

# SGR, erase, cursor, two-byte, charset, strings (OSC/DCS), shift-in, 8-bit CSI.
_SEQUENCES = [
    "\x1b[38;5;208m", "\x1b[K", "\x1b[5C", "\x1b[?25l", "\x1bM", "\x1b7", "\x1b(B",
    "\x1b]8;;http://h/p\x1b\\", "\x1b]0;title\x07", "\x1bP1$r0m\x1b\\", "\x0f", "\x9b31m",
]


_SHAPE_ONLY = {"cohere-api-key", "together-api-key", "mistral-api-key"}


def test_every_rule_through_every_sequence() -> None:
    from novafabric.capture.secrets import _RULES

    assert set(_SAMPLES) == {rule["id"] for rule in _RULES}
    failures = []
    for rule_id, (context, value) in _SAMPLES.items():
        tail = "@h/0" if rule_id in ("url-password", "url-token-userinfo") else ""
        tail = "%40h" if rule_id == "encoded-url-password" else tail
        tail = '"}' if rule_id in ("password-field", "credential-field", "api-key-field") else tail
        tail = '"}' if rule_id == "docker-auth" else tail
        tail = "'}" if rule_id == "cookie-jar" else tail
        for sequence in _SEQUENCES:
            # A shape-only key is not joined across a cursor movement.
            parted = rule_id in _SHAPE_ONLY and sequence == "\x1b[5C"
            texts = [
                "x " + context + sequence + value + tail + " z",
                "x " + context + value + sequence + tail + " z",
                *(
                    "x " + context + value[:at] + sequence + value[at:] + tail + " z"
                    for at in (2, len(value) // 2, len(value) - 1)
                ),
                # Split every three characters: long enough for YAML to fold it.
                "x " + context
                + sequence.join(value[i : i + 3] for i in range(0, len(value), 3))
                + tail + " z",
            ]
            for text in texts[:2] if parted else texts:
                written_forms = [
                    (text, lambda s: s),
                    (json.dumps(text), json.loads),
                    (repr(text), ast.literal_eval),
                    (yaml.safe_dump({"k": text}, allow_unicode=True),
                     lambda s: yaml.safe_load(s)["k"]),
                ]
                for written, decode in written_forms:
                    redacted = redact_secrets_in_text(written)
                    visible = _visible(decode(redacted))
                    if any(value[i : i + 8] in visible for i in range(len(value) - 7)):
                        failures.append((rule_id, written, redacted))
                    elif scan_text_rule_ids(redacted):
                        failures.append((rule_id, "residual", redacted))
    assert not failures, f"{len(failures)} failures, first: {failures[0]!r}"


def test_written_sequence_is_not_taken_for_the_head_of_a_key() -> None:
    # ``[5C`` and 30 characters read as a 32-character key.
    text = repr("redis://u:\x1b[5C" + ALNUM40[:30] + "@h/0")
    expected = repr("redis://u:\x1b[5C[REDACTED:url-password]@h/0")
    assert redact_secrets_in_text(text) == expected


def test_secret_in_a_hyperlink_target_beside_a_split_token() -> None:
    link = "\x1b]8;;postgresql://u:" + PASSWORD + "@h/x\x07"
    redacted = redact_secrets_in_text(link + GH[:9] + "\x1b[1m" + GH[9:] + "\x1b]8;;\x07")
    assert PASSWORD not in redacted
    _assert_gone(GH, redacted)


def test_github_pat_behind_one_glued_to_a_word() -> None:
    pat = "github_pat_" + ALNUM40
    redacted = redact_secrets_in_text("x" + pat + "\\x1b[K" + pat[::1] + " z")
    assert redacted.endswith("[REDACTED:github-fine-grained-pat] z")


@pytest.mark.parametrize("escape", ["\\x1b", "\\x1b["], ids=["lone-escape", "cut-off-csi"])
def test_a_stray_escape_before_a_split_key(escape: str) -> None:
    # A stray ESC can read as taking the key's first letter. What the key still
    # matches as written must go with the part only the view can see.
    head, body = "sk-ant-api03-Zz9yXx8wV", ALNUM40  # too short to match alone
    text = "a " + escape + head + "-" + body[:20] + "\\x1b[1m" + body[20:] + " z"
    redacted = redact_secrets_in_text(text)
    assert "Zz9yXx8wV" not in redacted and body[20:] not in redacted and body[:20] not in redacted


def test_large_artifact_with_a_split_value_behind_its_key_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.capture import secrets as secrets_mod

    monkeypatch.setattr(secrets_mod, "MAX_ARTIFACT_SCAN_BYTES", 1024)
    monkeypatch.setattr(secrets_mod, "_STREAM_WINDOW_BYTES", 4096)
    monkeypatch.setattr(secrets_mod, "_STREAM_OVERLAP_BYTES", 512)
    split = AWS_SECRET[:10] + "\\x1b[1m" + AWS_SECRET[10:]
    # The first window's cut point falls between the key name and the value.
    for pad in range(3540, 3600, 3):
        text = "." * pad + " aws_secret_access_key = " + split + " " + "ok " * 3000
        root = tmp_path / str(pad)
        _capsule(root, {"outputs/stdout.log": text.encode()})
        out = (root / "outputs/stdout.log").read_text()
        assert out == text.replace(split, "[REDACTED:aws-secret-access-key]"), pad


@pytest.mark.parametrize(
    "text",
    [
        "\x1b]0;x" + "\\\n        " * 12 + "\n",
        "printf '\\e]0;t \\\n" + "    word \\\n" * 12 + "'\n",
    ],
    ids=["raw", "shell-written"],
)
def test_unterminated_title_over_continued_lines_is_quick(text: str) -> None:
    # Exponential in the number of lines on the defect: an alarm ends the call,
    # so a regression fails in seconds instead of running for an hour.
    def too_slow(*_: object) -> None:
        raise AssertionError("matching took more than 5 s")

    previous = signal.signal(signal.SIGALRM, too_slow)
    signal.setitimer(signal.ITIMER_REAL, 5)
    try:
        redact_secrets_in_text(text)
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


@pytest.mark.parametrize("move", ["\x1b[1C", "\x1b[2D", "\x1b[21G", "\x1b[7;1H", "\x1b[3;9f"])
def test_words_placed_by_cursor_movement_are_not_one_token(move: str) -> None:
    text = move.join(["capture", "writes", "the", "output", "of", "each", "tool"] * 30)
    for written in (text, json.dumps(text)):
        assert redact_secrets_in_text(written) == written
        assert scan_text_rule_ids(written) == []
    # Two words that together have exactly the length of a shape-only key.
    for length in (32, 40):
        pair = ALNUM40[: length // 2] + move + ALNUM40[: length // 2]
        assert redact_secrets_in_text(pair) == pair


@pytest.mark.parametrize("value", [ALNUM40, ALNUM32, HEX64], ids=["cohere", "mistral", "together"])
def test_cursor_movement_ends_a_shape_only_token(value: str) -> None:
    split = value[:9] + "\x1b[1m" + value[9:]
    out = redact_secrets_in_text("key\x1b[1C" + split + "\x1b[20Gnext")
    _assert_gone(value, out)
    assert out.startswith("key\x1b[1C[REDACTED:") and out.endswith("\x1b[20Gnext")


_FIRST = {
    "anthropic": lambda r: "sk-ant-api03-" + r(40),
    "openai": lambda r: "sk-proj-" + r(40),
    "huggingface": lambda r: "hf_" + r(34),
    "github": lambda r: "ghp_" + r(36),
    "fine-grained": lambda r: "github_pat_" + r(40),
    "novafabric": lambda r: "nvfk_" + r(8) + "_" + r(32),
    "pinecone": lambda r: "pcsk_" + r(30),
}


@pytest.mark.parametrize(
    ("text", "left"),
    [
        (
            "key=sk-ant-api03-AbCdEfGhIjKlMnOpQrStUvWxYz0123456789\x1b[0m"
            "https://svc:" + PASSWORD + "@db.example/x",
            PASSWORD,
        ),
        (
            "sk-ant-api03-AbCdEfGhIjKlMnOpQrStUvWxYz0123456789\x1b[0mAWS_SECRET_ACCESS_KEY="
            + AWS_SECRET,
            AWS_SECRET,
        ),
    ],
    ids=["url", "aws-secret"],
)
def test_next_word_taken_by_a_key_match_is_still_redacted(text: str, left: str) -> None:
    # The key's match runs on into the word after the sequence. What follows it
    # must still be matched on its own, not left to a second pass that no longer
    # sees its anchor.
    for written in (text, json.dumps(text)):
        redacted = redact_secrets_in_text(written)
        assert left not in redacted
        assert "AbCdEfGhIjKl" not in redacted
        assert redact_secrets_in_text(redacted) == redacted


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_a_key_followed_by_an_anchored_secret_across_a_sequence(seed: int) -> None:
    rng = random.Random(seed)
    alphabet = string.ascii_letters + string.digits

    def draw(n: int, chars: str = alphabet) -> str:
        return "".join(rng.choice(chars) for _ in range(n))

    separators = ["\x1b[0m", "\x1b[0m ", " \x1b[0m", "\x1b(B", "\x1b[m\x1b(B", "\x1b[1C", "\x1b[K",
                  "\x1b]0;t\x07", "\\u001b[0m"]
    for name, make in _FIRST.items():
        for separator in separators:
            key = make(draw)
            password = "Pz" + draw(14)
            aws = draw(40, alphabet + "/+")
            for carrier, secret in (
                (f"postgresql://svc:{password}@db.example:5432/x", password),
                ("AWS_SECRET_ACCESS_KEY=" + aws, aws),
            ):
                text = "pre " + key + separator + carrier + " post"
                redacted = redact_secrets_in_text(text)
                assert secret not in redacted, (name, separator, redacted)
                assert key not in redacted, (name, separator, redacted)
                assert redacted.endswith(" post")


# The start of a sequence written just before JSON punctuation: the punctuation and the
# first letter after it read as the rest of the sequence.
@pytest.mark.parametrize("opener", [
    "\\u009b", "\\u001b", "\\u001b[", "\\u001b]0;", "\x9b",
])
@pytest.mark.parametrize("tail", [
    '","password":"x"}', '","n":"\\u0007tail9876xyz"}', '"},"b":{"c":"y"}', '","qrs"]',
])
def test_a_sequence_over_json_punctuation_leaves_the_line_valid(opener: str, tail: str) -> None:
    head = '["' if tail.endswith("]") else '{"a":{"m":"' if tail.startswith('"}') else '{"m":"'
    line = head + "password=abcd1234efgh" + opener + tail
    if tail.startswith('"}'):
        line += "}"
    before = json.loads(line, strict=False)
    out = redact_record_line(line)
    assert "abcd1234efgh" not in out
    assert type(json.loads(out, strict=False)) is type(before)
