"""A stretch between bad bytes that no name rule can match is not searched."""

from __future__ import annotations

from pathlib import Path

import pytest

from novafabric.capture import secrets as secrets_mod

VALUE = "hunter2" + "hunter2"

#: Stretches a name rule reads something in, in the spellings that could be missed.
NAMING = (
    f"retry with password={VALUE} after failure",
    f"retry with PassPhrase: {VALUE} after failure",
    f"export CLIENT_SECRET={VALUE} then run",
    f'{{"refreshToken": "{VALUE}"}} was sent',
    f'{{"Api-Key": "{VALUE}"}} was sent',
    f"the access_key={VALUE} was sent",
    f"retry with pa\u017f\u017fword={VALUE} after failure",  # long s folds to s
    f"retry with pass\x1b[0mword={VALUE} after failure",
    "the value [REDACTED:named-secret-value] and more text",
)


def test_the_name_rules_are_the_ones_the_skip_was_written_for() -> None:
    # A new name rule must be checked against `_names_nothing` before it is added here.
    assert {rule["id"] for rule in secrets_mod._NAME_RULES} == {
        "password-field", "credential-field", "api-key-field", "named-secret-value",
    }


@pytest.mark.parametrize("piece", NAMING)
def test_a_piece_that_could_name_a_value_is_searched(piece: str) -> None:
    assert not secrets_mod._names_nothing(piece)


def test_a_long_piece_is_searched() -> None:
    assert not secrets_mod._names_nothing("x " * secrets_mod._GAP_MAX)


def test_a_nameless_piece_is_not_searched_and_the_masking_is_the_same(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ordinary = b"2026-01-01 INFO worker step ok latency=12ms \x80 id=42 shard done\n"
    named = f"retry with password={VALUE} after \x00failure\n".encode() + b"\x80\n"
    data = ordinary * 50 + named
    searched: list[str] = []
    matches = secrets_mod._matches

    def spy(text: str, rules: list[dict[str, object]]) -> list[object]:
        searched.append(text)
        return matches(text, rules)

    def masked(name: str) -> bytes:
        capsule = tmp_path / name
        capsule.mkdir()
        (capsule / "run.log").write_bytes(data)
        scanner = secrets_mod.SecretScannerV0(capsule, "run1")
        with (capsule / "run.log").open("rb") as fh:
            scanner._mask_named_in_text(fh, "run.log", "log", len(data), 0o600, "sha256:0")
        return (capsule / "run.log").read_bytes()

    monkeypatch.setattr(secrets_mod, "_matches", spy)
    skipping = masked("skipping")
    assert searched and all("password" in piece for piece in searched)
    monkeypatch.setattr(secrets_mod, "_names_nothing", lambda piece: False)
    assert masked("searching") == skipping
    assert VALUE.encode() not in skipping
