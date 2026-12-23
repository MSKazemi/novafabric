"""The issued-token store works where ``flock`` is unavailable, and pruning keeps unreadable lines.

* A filesystem that refuses ``flock`` (Lustre mounted without it answers ENOSYS) must not stop
  a token from being issued or revoked: a revocation that raises leaves the token active.
  The lock falls back to the in-process one, as the capture line writer does.
* Pruning removes what is provably over. A line that cannot be parsed is not provably over;
  it stays, byte for byte.
"""

from __future__ import annotations

import errno
import json
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

fcntl = pytest.importorskip("fcntl")
pytest.importorskip("fastapi")

from novafabric.serve import token_store  # noqa: E402

START = datetime(2026, 12, 22, 12, 0, 0, tzinfo=timezone.utc)
TTL = 900


def _secret(n: int) -> str:
    return f"viewer-token-{n:04d}-abcdefghijklmnopqrstuvwxyz"


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    h = tmp_path / "home"
    (h / ".novafabric").mkdir(parents=True)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: h))
    monkeypatch.setenv("NOVAFABRIC_HOME", str(h / ".novafabric"))
    yield h


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> dict[str, datetime]:
    now = {"at": START}
    monkeypatch.setattr(token_store, "_now", lambda: now["at"])
    return now


@pytest.fixture
def no_flock(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(fd: int, op: int) -> None:
        raise OSError(errno.ENOSYS, "Function not implemented")

    monkeypatch.setattr(fcntl, "flock", refuse)


@pytest.mark.usefixtures("no_flock")
def test_issuing_works_where_flock_is_unsupported(home: Path) -> None:
    record = token_store.issue("viewer", _secret(1), "read")
    assert token_store.find_active(_secret(1)) is not None
    assert record["fingerprint"] == token_store.fingerprint(_secret(1))


@pytest.mark.usefixtures("no_flock")
def test_revoking_works_where_flock_is_unsupported(home: Path) -> None:
    record = token_store.issue("viewer", _secret(1), "read")
    assert token_store.revoke(record["fingerprint"]) is True
    assert token_store.find_active(_secret(1)) is None


@pytest.mark.usefixtures("no_flock")
def test_revoking_a_label_works_where_flock_is_unsupported(home: Path) -> None:
    token_store.issue("viewer", _secret(1), "read")
    token_store.issue("viewer", _secret(2), "read")
    assert token_store.revoke_label("viewer") == 2
    assert token_store.find_active(_secret(1)) is None
    assert token_store.find_active(_secret(2)) is None


def test_a_lock_that_is_merely_busy_is_still_waited_for(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only "this filesystem has no flock" falls back; any other failure is not swallowed."""

    def broken(fd: int, op: int) -> None:
        raise OSError(errno.EIO, "Input/output error")

    monkeypatch.setattr(fcntl, "flock", broken)
    with pytest.raises(OSError) as caught:
        token_store.issue("viewer", _secret(1), "read")
    assert caught.value.errno == errno.EIO


def test_pruning_keeps_a_line_that_cannot_be_parsed(home: Path, clock: dict[str, datetime]) -> None:
    token_store.issue("old", _secret(1), "read", ttl_s=TTL)
    path = token_store.tokens_path()
    torn = '{"label": "half-written", "fingerprint": "abc'  # a torn append: not JSON
    path.write_text(path.read_text() + torn + "\n")
    clock["at"] = START + timedelta(seconds=TTL)  # the first record ends here

    token_store.issue("new", _secret(2), "read", ttl_s=TTL)

    lines = path.read_text().splitlines()
    assert torn in lines, "the unreadable line was thrown away by pruning"
    assert [json.loads(x)["label"] for x in lines if x != torn] == ["new"]
    assert token_store.find_active(_secret(1)) is None
    assert token_store.find_active(_secret(2)) is not None


@pytest.mark.parametrize("by", ["fingerprint", "label"])
def test_revoking_keeps_the_lines_it_does_not_revoke(home: Path, by: str) -> None:
    token_store.issue("other", _secret(1), "read")
    record = token_store.issue("viewer", _secret(2), "read")
    path = token_store.tokens_path()
    torn = '{"label": "viewer", "fingerprint": "abc'  # a torn append: not JSON
    path.write_text(path.read_text() + torn + "\n")
    before = path.read_text().splitlines()

    if by == "fingerprint":
        assert token_store.revoke(record["fingerprint"]) is True
    else:
        assert token_store.revoke_label("viewer") == 1

    lines = path.read_text().splitlines()
    assert [lines[0], lines[2]] == [before[0], torn]
    assert json.loads(lines[1]) == {**record, "revoked": True}
    assert token_store.find_active(_secret(2)) is None
    assert token_store.find_active(_secret(1)) is not None
