"""The local server token file always holds the token the server accepts (ADR-0184).

``ensure_local_token`` used to return a fresh random token whenever the token
file was empty, without writing it: the start-up message sent the operator to an
empty file, and every server worker held a different secret. Several workers
starting with no file each wrote a token of their own, so only the last one's
token was on disk. A non-UTF-8 file raised ``UnicodeDecodeError`` at start-up.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from novafabric._paths import server_token_path
from novafabric.server import local_token
from novafabric.server.local_token import (
    TOKEN_ENV,
    ensure_local_token,
    generate_token,
)


@pytest.fixture(autouse=True)
def _no_env_token(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(TOKEN_ENV, raising=False)


def _token_file() -> Path:
    path = server_token_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


@pytest.mark.parametrize("content", ["", "\n", "   \n\t\n"])
def test_an_empty_token_file_is_rewritten_with_the_token_in_use(content: str) -> None:
    path = _token_file()
    path.write_text(content, encoding="utf-8")

    token, returned_path = ensure_local_token()

    assert returned_path == path
    assert token
    assert path.read_text(encoding="utf-8").strip() == token


def test_two_resolutions_after_an_empty_file_agree() -> None:
    _token_file().write_text("", encoding="utf-8")

    first, _ = ensure_local_token()
    second, _ = ensure_local_token()

    assert first == second


def test_a_worker_that_loses_the_create_race_adopts_the_winners_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = _token_file()
    assert not path.exists()
    real_write = local_token.write_private_file

    def peer_wins(target: Path, data: bytes, *, exclusive: bool = False) -> Path:
        if exclusive:
            # Another worker created the file between our read and our create.
            real_write(target, b"winner-token\n")
        return real_write(target, data, exclusive=exclusive)

    monkeypatch.setattr(local_token, "write_private_file", peer_wins)

    token, _ = ensure_local_token()

    assert token == "winner-token"
    assert path.read_text(encoding="utf-8").strip() == "winner-token"


def test_a_filesystem_without_hard_links_still_gets_the_token_file(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = _token_file()
    real_write = local_token.write_private_file

    def no_links(target: Path, data: bytes, *, exclusive: bool = False) -> Path:
        if exclusive:
            raise PermissionError(1, "Operation not permitted")
        return real_write(target, data)

    monkeypatch.setattr(local_token, "write_private_file", no_links)

    token, _ = ensure_local_token()

    assert path.read_text(encoding="utf-8").strip() == token


def test_a_non_utf8_token_file_does_not_crash_and_is_kept() -> None:
    path = _token_file()
    path.write_bytes(b"\xff\xfe\x00garbage")

    token = generate_token()
    resolved, _ = ensure_local_token()

    assert token
    assert resolved
    assert path.read_bytes() == b"\xff\xfe\x00garbage"


def test_a_stored_token_is_still_reused_unchanged() -> None:
    path = _token_file()
    path.write_text("stored-token\n", encoding="utf-8")

    token, _ = ensure_local_token()

    assert token == "stored-token"
    assert path.read_text(encoding="utf-8") == "stored-token\n"
