"""Two names can map to one keyring file; the second one must not get the first one's key."""

from __future__ import annotations

from pathlib import Path

import pytest

from novafabric.trust.keyring import (
    KeyNameCollisionError,
    ensure_keypair,
    key_path_for,
)


@pytest.fixture(autouse=True)
def _keyring(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("NOVAFABRIC_KEYRING_DIR", str(tmp_path / "keyring"))


@pytest.mark.parametrize(
    ("first", "second"), [("a@b", "a_at_b"), ("a_at_b", "a@b"), ("team/a", "team_a")]
)
def test_a_second_name_for_the_same_file_is_refused(first: str, second: str) -> None:
    _, fingerprint = ensure_keypair(first)

    for create in (True, False):
        with pytest.raises(KeyNameCollisionError, match="belongs to the name"):
            ensure_keypair(second, create=create)

    assert ensure_keypair(first, create=False)[1] == fingerprint


def test_a_key_without_a_record_loads_for_its_at_name_only() -> None:
    ensure_keypair("a@b")
    key_path_for("a@b").with_suffix(".identity").unlink()

    assert ensure_keypair("a@b", create=False)
    with pytest.raises(KeyNameCollisionError, match="does not record"):
        ensure_keypair("a_at_b")


def test_writing_the_name_into_the_record_allows_an_at_spelled_name() -> None:
    _, fingerprint = ensure_keypair("a_at_b")
    record = key_path_for("a_at_b").with_suffix(".identity")
    record.unlink()
    record.write_text("a_at_b\n")

    assert ensure_keypair("a_at_b", create=False)[1] == fingerprint


def test_a_new_key_replaces_a_stale_record() -> None:
    ensure_keypair("a@b")
    key_path_for("a@b").unlink()

    _, fingerprint = ensure_keypair("a_at_b")

    assert ensure_keypair("a_at_b", create=False)[1] == fingerprint


@pytest.mark.parametrize("name", ["alice ", " alice", "a\udcff"])
def test_a_name_is_accepted_again_as_it_was_given(name: str) -> None:
    _, fingerprint = ensure_keypair(name)

    assert ensure_keypair(name)[1] == fingerprint
