"""ADR-0261 — the redaction pack must not destroy digests and identifiers.

Three rules matched a bare token by length alone, so a 40-hex git commit id, a
32-hex MD5 and a bare UUID were redacted as if they were API keys. In an
evidence system that is the more damaging error: those tokens are how capsules
address their own content and identify their own runs.

The guards are structural, not contextual. A SHA-1 is 40 characters of
lowercase hex; a Cohere key draws 40 characters from a 62-character alphabet.
Rejecting the all-hex case therefore costs (16/62)**40 of recall -- far below
any rate these tests could observe -- while removing the false-positive class
entirely. The property tests below assert both halves of that trade.
"""

from __future__ import annotations

import json
import random
import string
from pathlib import Path

import pytest

from novafabric.capture.secrets import (
    _RULES,
    PACK_VERSION,
    SecretScannerV0,
    mask_secret_flag_values,
    redact_secrets_in_text,
    scan_text_rule_ids,
)

_BY_ID = {r["id"]: r["pattern"] for r in _RULES}

_ALNUM = string.ascii_letters + string.digits
_HEX = "0123456789abcdef"


def test_pack_version_records_the_guard_change() -> None:
    # Compared as numbers: as text, "0.10.0" sorts before "0.5.0".
    assert tuple(int(part) for part in PACK_VERSION.split(".")) >= (0, 5, 0)


@pytest.mark.parametrize(
    ("rule_id", "sample"),
    [
        # git commit ids -- `git rev-parse HEAD` is an ordinary agent tool call
        ("cohere-api-key", "8f14e45fceea167a5a36dedd4bea2543deadbeef"),
        ("cohere-api-key", "a" * 40),
        # MD5 digests
        ("mistral-api-key", "d41d8cd98f00b204e9800998ecf8427e"),
        ("mistral-api-key", "0" * 32),
        # a NovaFabric run id is a UUID, and so was a legacy Pinecone key:
        # structurally identical, so the rule no longer guesses
        ("pinecone-api-key", "550e8400-e29b-41d4-a716-446655440000"),
        # the ADR-0125 guard this one generalises must keep holding
        ("together-api-key", "sha256:" + "a" * 64),
        ("together-api-key", "outputs/" + "b" * 64),
    ],
)
def test_benign_capsule_tokens_survive(rule_id: str, sample: str) -> None:
    assert _BY_ID[rule_id].search(sample) is None, (
        f"{rule_id} redacted a benign capsule token: {sample!r}"
    )


@pytest.mark.parametrize(
    ("rule_id", "sample"),
    [
        ("pinecone-api-key", "pckey_prodlabel_9f8e7d6c5b4a3210ABCDzz"),
        ("pinecone-api-key", "pcsk_9f8e7d6c5b4a32109f8e7d6c5b4a3210"),
        ("together-api-key", "b" * 64),
        ("cohere-api-key", "A" * 40),
    ],
)
def test_real_key_shapes_are_still_caught(rule_id: str, sample: str) -> None:
    assert _BY_ID[rule_id].search(sample) is not None, (
        f"{rule_id} missed a real key shape: {sample!r}"
    )


@pytest.mark.parametrize(
    ("rule_id", "length"), [("cohere-api-key", 40), ("mistral-api-key", 32)]
)
def test_recall_on_random_keys_is_unaffected(rule_id: str, length: int) -> None:
    """A key drawn from the full alphabet is still matched, every time."""
    rng = random.Random(1234)
    missed = [
        s
        for _ in range(5000)
        if _BY_ID[rule_id].search(s := "".join(rng.choices(_ALNUM, k=length))) is None
    ]
    assert not missed, f"{rule_id} missed {len(missed)} random keys, e.g. {missed[:1]}"


@pytest.mark.parametrize(
    ("rule_id", "length"), [("cohere-api-key", 40), ("mistral-api-key", 32)]
)
def test_no_digest_is_ever_flagged(rule_id: str, length: int) -> None:
    """The false-positive class is closed, not merely narrowed."""
    rng = random.Random(4321)
    hits = [
        s
        for _ in range(5000)
        if _BY_ID[rule_id].search(s := "".join(rng.choices(_HEX, k=length))) is not None
    ]
    assert not hits, f"{rule_id} flagged {len(hits)} digests, e.g. {hits[:1]}"


# An exception class name of exactly 32 letters has the shape of a Mistral key, and a
# traceback in a captured stderr is full of them. Unlike a digest, this costs a little
# recall: about 5e-12 of all 32-character alphanumeric strings read as such a name.
_EXCEPTION_NAMES = [
    "ReplayToolRecordNotServableError",
    "ReplayOverrideUnenforceableError",
    "UnsupportedHTTPRedirectException",
    "DeprecatedConfigurationKeWarning",
]


@pytest.mark.parametrize("name", _EXCEPTION_NAMES)
@pytest.mark.parametrize(
    "template",
    [
        "{}",
        "novafabric.replay.{}: no record for this call\n",
        "raise {}(message)",
        "<class 'novafabric.replay.{}'>",
        '{{"stderr": "Traceback\\n{}: boom"}}',
        # Python 3.13 colours the exception name of a traceback
        "\x1b[1;35m{}\x1b[0m: boom",
        # a title sequence before it sends the match through the control-sequence view
        "\x1b]0;t\x07{}\x1b(B done",
    ],
)
def test_an_exception_class_name_is_not_a_key(name: str, template: str) -> None:
    assert len(name) == 32
    text = template.format(name)
    assert redact_secrets_in_text(text) == text
    assert scan_text_rule_ids(text) == []


def test_a_traceback_in_stderr_keeps_the_class_name(tmp_path: Path) -> None:
    name = _EXCEPTION_NAMES[0]
    key = "Zq7Rt9Lm2Nb4Vc6X" + "z8Qw1Er3Ty5Ui0Op"
    stderr = tmp_path / "outputs" / "stderr.txt"
    stderr.parent.mkdir()
    stderr.write_text(f"novafabric.replay.{name}: boom\nkey {key}\n", encoding="utf-8")

    SecretScannerV0(capsule_dir=tmp_path, run_id="run").scan_and_redact()

    assert stderr.read_text(encoding="utf-8") == (
        f"novafabric.replay.{name}: boom\nkey [REDACTED:mistral-api-key]\n"
    )


@pytest.mark.parametrize(
    ("head", "tail"),
    [
        # one digit: no exception name of ours, and most random keys hold several
        ("ReplayToolRecord", "N0tServableError"),
        # the suffix is not at the end
        ("ReplayToolRecord", "NotServableErrors"[1:]),
        ("ErrorReplayTool", "RecordNotServable"),
        # not CamelCase words
        ("replayToolRecord", "NotServableError"),
        ("ReplayToolRecord", "NotServableerror"),
        ("ReplayToolRecord", "NotServableERROR"),
        # CamelCase without the suffix: a random key of letters can look like this
        ("OpenAIResponsesS", "treamAccumulator"),
    ],
)
def test_a_key_that_only_resembles_an_exception_name_is_still_caught(
    head: str, tail: str
) -> None:
    value = head + tail
    assert len(value) == 32
    for text in (value, f"key: {value}\n", json.dumps(f"a\n{value}"), f"\x1b(B{value}\x1b(B"):
        assert value not in redact_secrets_in_text(text), text
        assert "mistral-api-key" in scan_text_rule_ids(text), text


def test_a_secret_flag_still_masks_a_value_that_reads_as_an_exception_name() -> None:
    name = _EXCEPTION_NAMES[0]
    assert name not in " ".join(mask_secret_flag_values(["x", "--api-key", name]))
