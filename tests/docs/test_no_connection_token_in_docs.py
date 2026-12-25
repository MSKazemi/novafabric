"""No document, example output or picture may carry a connection token.

``nova serve`` and ``nova server start`` accept a token, and a pasted terminal or a
screenshot is the easy way to publish one. The sweep covers what the public repository
carries and a reader sees: documents, examples, integrations and deployment files.

A finding is reported as file and line only. Printing the value would copy the token
into the CI log.

What this cannot see: a short token a person chose, written without any context, and
text in a raster image. Every raster image is therefore pinned by digest, so a new or
changed screenshot has to be looked at before it is listed.
"""

from __future__ import annotations

import hashlib
import re
import secrets
from pathlib import Path

import pytest
from _public_tree import tracked_paths

REPO = Path(__file__).resolve().parents[2]

ROOTS = ("docs/", "examples/", "integrations/", "deploy/", "changelog.d/", ".github/")
TEXT_ANYWHERE = (".md", ".mdx", ".txt")
RASTER = (
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".avif", ".bmp", ".ico", ".pdf", ".mp4", ".webm",
)

#: Raster images somebody has looked at, by content. Look for a token before adding one.
REVIEWED_IMAGES = {
    "docs/assets/console/five-areas-1440-dark.png": "885342ce50d2d56c60adc2ffa8af4cc5642326b443d380f2ffe704cdf798716d",
    "docs/assets/console/five-areas-390-light.png": "8c10e542bc83d8b3fef95cf66b30a90a1a3ceb14bc9aa3d6354b720b92db65fe",
    "docs/assets/social-preview.png": "cc8827024ea958cced43df298e8fd0f314bee3e1d0cf1777e8e5ea32f936e778",
    "integrations/claude-plugin/.claude-plugin/icon.png": "a62ffc54a19fbea605ab03e434d8ccaf5d09ae2905981d83e676bb6bed6cfa47",
}

# ``secrets.token_urlsafe(32)``, which makes the token of both servers, a ticket, a page
# key and a session id: 43 characters. ``nvfk_`` API keys and ``nvwh_`` webhook secrets
# end in one. The guards leave out a part of a longer string and a padded base64 digest.
_GENERATED = re.compile(
    r"(?<![A-Za-z0-9_\-+/])(?:nv(?:fk|wh)_[A-Za-z0-9_\-]{8}_)?"
    r"(?P<value>[A-Za-z0-9_\-]{43})(?![A-Za-z0-9_\-+/=])"
)
# A value in a place where a connection token goes, whatever made it (``openssl rand``).
_IN_CONTEXT = re.compile(
    r"(?:[?&#](?:access_)?(?:token|ticket|page_key)=|\bbearer\s+"
    r"|\bNOVA[A-Z_]*_TOKEN[\"']?\s*[=:]\s*[\"']?|\bauth token[^:\n]{0,40}:\s*)"
    r"(?P<value>[A-Za-z0-9_\-.+/]{16,})",
    re.IGNORECASE,
)
_TAG = re.compile(r"<[^>]*>")


def _looks_random(value: str) -> bool:
    """Not a name, a word or a run of one letter: letters, digits and few repeats."""
    return (
        any(c.isalpha() for c in value)
        and any(c.isdigit() for c in value)
        and len(set(value)) >= 10
    )


def _lines_with_a_token(text: str) -> list[int]:
    found: set[int] = set()
    # A picture of a terminal splits one word over several elements, so it is also
    # read without its tags. Line breaks inside a tag are kept, for the line number.
    for view in (text, _TAG.sub(lambda m: "\n" * m.group().count("\n"), text)):
        for match in _GENERATED.finditer(view):
            value = match["value"]
            if _looks_random(value) and value.lower() != value != value.upper():
                found.add(view.count("\n", 0, match.start()) + 1)
        for match in _IN_CONTEXT.finditer(view):
            if _looks_random(match["value"]):
                found.add(view.count("\n", 0, match.start("value")) + 1)
    return sorted(found)


def _swept() -> list[str]:
    return [
        path
        for path in tracked_paths(REPO)
        if (path.startswith(ROOTS) or path.endswith(TEXT_ANYWHERE)) and (REPO / path).is_file()
    ]


def test_the_sweep_is_not_vacuous() -> None:
    files = _swept()
    # The floor must hold without changelog.d/: a release folds every fragment away.
    assert len(files) > 500, f"expected the public documents, got {len(files)} files"
    for path in ("README.md", "docs/dashboard.md", "docs/assets/demo.svg"):
        assert path in files
    assert any(path.startswith("examples/") for path in files)


def test_no_document_or_example_output_carries_a_connection_token() -> None:
    found = [
        f"{path}:{line}"
        for path in _swept()
        if not path.endswith(RASTER)
        for line in _lines_with_a_token((REPO / path).read_text("utf-8", errors="ignore"))
    ]
    assert not found, (
        "these lines hold what looks like a connection token (value not shown). If it is "
        "real, revoke it first; then write a placeholder such as <token>:\n  "
        + "\n  ".join(found)
    )


def test_every_raster_image_was_looked_at() -> None:
    images = {
        path: hashlib.sha256((REPO / path).read_bytes()).hexdigest()
        for path in _swept()
        if path.endswith(RASTER)
    }
    changed = sorted(p for p, digest in images.items() if REVIEWED_IMAGES.get(p) != digest)
    assert not changed, (
        "text in an image cannot be scanned. Look at each for a token or a ?ticket= link, "
        f"then list its SHA-256 in REVIEWED_IMAGES: {changed}"
    )
    assert set(REVIEWED_IMAGES) <= set(images), "REVIEWED_IMAGES lists an image that is gone"


# A fixed sample, built from two pieces so that no scanner takes it for a real one.
_SAMPLE = "q7Zt_3mVb9Xw-Kc2" + "RfYh8LpN4sJd6TgAe1UiOo5MxQz"


@pytest.mark.parametrize(
    "line",
    [
        _SAMPLE,
        f"Local auth token (OIDC disabled): {_SAMPLE}",
        f"http://127.0.0.1:4321/dashboard?ticket={_SAMPLE}",
        f"curl -H 'Authorization: Bearer {_SAMPLE}'",
        "nvfk_" + "ab12CD-_" + "_" + _SAMPLE,
        "NOVAFABRIC_SERVER_TOKEN=" + "9f86d081" * 2 + "a1b2c3d4" * 6,
        '"NOVAFABRIC_SERVE_TOKEN": "' + "my-pinned-" + 'token-2026"',
        f"<text>http://localhost/?tick</text><text>et={_SAMPLE[:20]}</text>"
        f"<text>{_SAMPLE[20:]}</text>",
    ],
)
def test_each_form_of_a_token_is_found(line: str) -> None:
    assert _lines_with_a_token(f"first\n{line}\nlast") == [2]


def test_generated_tokens_are_found() -> None:
    # A token with no digit or no capital is possible but rarer than one in a thousand.
    missed = sum(_lines_with_a_token(secrets.token_urlsafe(32)) != [1] for _ in range(200))
    assert missed <= 5, f"{missed} of 200 generated tokens were missed"


@pytest.mark.parametrize(
    "line",
    [
        "curl -H 'Authorization: Bearer <token>' http://127.0.0.1:7433/v0/assets",
        "http://127.0.0.1:4321/api/stats?token=<token>",
        "NOVAFABRIC_SERVER_TOKEN=$NOVAFABRIC_SERVER_TOKEN",
        "NOVAFABRIC_SERVER_TOKEN: novafabric_server_token_file",
        "Bearer xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx1",
        "sha256:" + "9f86d081884c7d65" * 4,
        "sha256-" + _SAMPLE + "=",
        "tests/docs/test_a_long_name_with_43_characters_01.py",
    ],
)
def test_placeholders_names_and_digests_are_left_alone(line: str) -> None:
    assert _lines_with_a_token(line) == []
