"""A character that nobody sees does not keep a secret from the redaction rules.

The line rules serve the support bundle, exception texts, the audit log and the SIEM
export. A zero-width space or a control byte inside a secret changes nothing for who
reads it, so it changes nothing for the rules either.
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from novafabric.audit.siem_export import redact_record
from novafabric.support_bundle._collect import collect_recent_logs, collect_redacted_config
from novafabric.support_bundle._redact import (
    REDACTED,
    mask_record_text,
    redact_line,
    redact_private_key_blocks,
    redact_value,
)
from novafabric.support_bundle._scrub import LocalIdentity, scrub_text

#: Built from two pieces: a literal that looks like a key is refused on push.
KEY = "sk-ant-" + "a1B2c3D4" * 4
BEGIN = "-----BEGIN " + "PRIVATE KEY-----"
END = "-----END " + "PRIVATE KEY-----"
BODY = "MIIEvQIBADANBgkqhkiG9w0BAQEFAASC" * 2
INVISIBLE = {
    "zero-width space": "\u200b",
    "zero-width joiner": "\u200d",
    "word joiner": "\u2060",
    "byte-order mark": "\ufeff",
    "soft hyphen": "\u00ad",
    "right-to-left override": "\u202e",
    "variation selector": "\ufe0f",
    "arabic number sign": "\u0600",
    "annotation anchor": "\ufff9",
    "tag character": "\U000e0061",
    "null": "\x00",
    "bell": "\x07",
    "escape": "\x1b",
}
SECRETS = [
    ("password=hunter2x9", "hunter2x9"),
    ("Authorization: Bearer abcdEFGH12345678", "abcdEFGH12345678"),
    (f"the provider refused {KEY} today", KEY),
    ("postgresql://erin:s3cretpw9@db/nova", "s3cretpw9"),
]


def _seen(text: str) -> str:
    return text.translate({ord(ch): None for ch in INVISIBLE.values()})


def _split(secret: str, invisible: str) -> list[str]:
    """*secret* with *invisible* at each place inside it in turn, and at all of them."""
    once = [secret[:at] + invisible + secret[at:] for at in range(1, len(secret))]
    return [*once, invisible.join(secret)]


@pytest.mark.parametrize("invisible", INVISIBLE.values(), ids=list(INVISIBLE))
@pytest.mark.parametrize(("line", "secret"), SECRETS, ids=["named", "header", "key", "url"])
def test_a_split_secret_is_masked_in_a_line(invisible: str, line: str, secret: str) -> None:
    for written in _split(line, invisible):
        found = _seen(redact_line(written))
        assert secret[-6:] not in found and REDACTED in found, repr(written)


@pytest.mark.parametrize("invisible", INVISIBLE.values(), ids=list(INVISIBLE))
def test_a_split_secret_is_masked_in_a_record_for_good(invisible: str) -> None:
    """The audit log and the SIEM export read a text with these characters out too."""
    for written in _split("password=hunter2x9", invisible):
        assert "er2x9" not in _seen(mask_record_text(written)), repr(written)
        record = redact_record({"args": {"p": written}, "error": written}, "dashboard")
        assert "er2x9" not in _seen(str(record["args"]["p"]) + str(record["error"]))


@pytest.mark.parametrize("invisible", ["\u200b", "\x00", "\u00ad"], ids=["zwsp", "nul", "shy"])
def test_a_split_key_block_is_masked_over_its_lines(invisible: str) -> None:
    for marker in (BEGIN, END):
        for at in range(1, len(marker)):
            split = marker[:at] + invisible + marker[at:]
            block = "\n".join([BEGIN, BODY, END]).replace(marker, split)

            found = redact_private_key_blocks(f"loading\n{block}\ndone")

            assert BODY not in found, repr(split)
            assert found.startswith("loading\n")
            # A split END line stays unread as written, so the rest is masked with it.
            assert marker == END or found.endswith("\ndone")


def test_a_split_name_still_names_a_secret_value() -> None:
    value = {
        "pass\u200bword": "hunter2x9",
        "headers": [["Coo\u00adkie", "sid=hunter2x9"]],
        "argv": ["run", "--to\x00ken", "hunter2x9"],
    }

    assert "hunter2x9" not in repr(redact_value(value))


def test_a_split_secret_does_not_reach_a_support_bundle(tmp_path: Path) -> None:
    (tmp_path / "nova.log").write_text(
        f"start\n{BEGIN[:9]}\u200b{BEGIN[9:]}\n{BODY}\n{END}\n"
        "password=hun\u200bter2x9\nrefused sk-\u2060" + KEY[3:] + "\n",
        encoding="utf-8",
    )
    config = tmp_path / "server.yaml"
    config.write_text('"pass\\u200bword": hunter2x9\nnote: "token=hun\\u200bter2x9"\n')

    log = collect_recent_logs(24, log_dir=tmp_path)["logs/nova.log"]
    shown = collect_redacted_config(config, LocalIdentity())

    assert BODY not in log and "ter2x9" not in log and KEY[-8:] not in log
    assert shown is not None and "ter2x9" not in shown


def test_a_split_secret_does_not_reach_an_exception_text() -> None:
    pytest.importorskip("fastapi")
    from novafabric.serve.safe_errors import redacted_exception_text

    message = "password=hun\u200bter2x9 and\n" + f"{BEGIN[:9]}\x00{BEGIN[9:]}\n{BODY}"
    try:
        raise ValueError(message)
    except ValueError as exc:
        found = redacted_exception_text(exc)

    assert "ter2x9" not in found and BODY not in found


def test_a_split_secret_does_not_reach_the_audit_state() -> None:
    pytest.importorskip("fastapi")
    from novafabric.serve import audit

    state, findings = audit._redact_state({"url": "postgresql://erin:s3cre\u200btpw9@db/nova"})

    assert "tpw9" not in repr(state) and findings == ["redacted"]


@pytest.mark.parametrize(
    "path",
    [
        "/home/erin/.novafabric/registry.db",
        "/scratch/erin/run",
        r"C:\Users\erin\x.db",
        "user=erin",
        "on buildbox-7 today",
    ],
)
@pytest.mark.parametrize("invisible", ["\u200b", "\x00", "\u00ad"], ids=["zwsp", "nul", "shy"])
def test_a_split_name_of_a_person_or_machine_is_scrubbed(path: str, invisible: str) -> None:
    identity = LocalIdentity(homes=("/home/erin",), user="erin", hostnames=("buildbox-7",))
    for written in _split(path, invisible):
        found = _seen(scrub_text(written, identity))
        assert "erin" not in found and "buildbox" not in found, repr(written)


@pytest.mark.parametrize(
    "line",
    [
        "می\u200cخواهم این را ببینم",
        "a family: \U0001f468\u200d\U0001f469\u200d\U0001f467 \u2764\ufe0f",
        "\x1b[32mok\x1b[0m \x07 \x00 done",
    ],
    ids=["persian", "emoji", "terminal"],
)
def test_a_line_with_nothing_to_mask_is_left_as_written(line: str) -> None:
    identity = LocalIdentity(user="erin")

    assert redact_line(line) == line
    assert redact_private_key_blocks(line) == line
    assert scrub_text(line, identity) == line


def test_the_words_and_colours_beside_a_mask_stay_as_written() -> None:
    persian = "می\u200cخواهم"
    line = f"\x1b[32m{persian}\x1b[0m password=hun\u200bter2x9\n{persian}"

    assert redact_line(line) == f"\x1b[32m{persian}\x1b[0m password={REDACTED}\n{persian}"


@pytest.mark.parametrize(
    "piece",
    [
        "a\u200b",
        "a \u200b",
        "password=\u200b",
        "token='\u200b",
        "Bearer \u200b",
        "://a:\u200b",
        "--token \u200bx'",
        "\x00AKIA",
        f"{BEGIN}\u200b\n",
    ],
)
def test_a_long_line_of_split_shapes_is_read_in_linear_time(piece: str) -> None:
    line = (piece * 120_000)[:120_000]
    identity = LocalIdentity(homes=("/home/erin",), user="erin", hostnames=("buildbox-7",))
    started = time.perf_counter()

    redact_line(line)
    scrub_text(line, identity)

    assert time.perf_counter() - started < 10
