"""A token alone as URL userinfo is redacted; plain user names are not."""

from __future__ import annotations

import pytest

from novafabric.capture.secrets import redact_secrets_in_text
from novafabric.support_bundle._redact import redact_line

# Built from two pieces so that no push protection reads it as a real key.
TOKEN = "q7Zk2mVx9TbL" + "4sNd8RwY3cHf"


@pytest.mark.parametrize(
    "url",
    [
        f"https://{TOKEN}@git.example.com/org/repo.git",
        f"HTTP://{TOKEN}@host/x",
        f"git+https://{TOKEN}@host/pkg",
    ],
)
def test_token_only_url_is_redacted(url: str) -> None:
    for redact in (redact_secrets_in_text, redact_line):
        out = redact(f"clone {url} now")
        assert TOKEN not in out
        assert "@" in out and out.endswith(" now")


@pytest.mark.parametrize(
    "url",
    [
        "git@github.com:org/repo.git",
        "ssh://git@host/repo",
        f"ssh://{TOKEN}@host/repo",
        "https://alice@host/repo",
        "https://deploy-service-account@host/repo",
        "https://123456789012345678901234@host/x",
        "https://john.smith1984.longer.name@host/x",
        f"https://host/path/{TOKEN}@v1",
    ],
)
def test_plain_user_names_stay(url: str) -> None:
    for redact in (redact_secrets_in_text, redact_line):
        assert redact(url) == url
