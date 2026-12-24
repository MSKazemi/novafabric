"""A credential named by a URL query parameter is masked in URLs and in other text.

The value of ``?api-key=``/``?client_secret=`` has no shape a scanner rule knows,
so it is masked by its name: in a recorded request URL and, through the
``url-credential`` rule, in captured output such as an exception message.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from novafabric.capture.events import _url_for_record
from novafabric.capture.secrets import SecretScannerV0, redact_secrets_in_text

_VALUE = "NOTREAL0" + "token1value"
_MARK = "[REDACTED:url-credential]"

_NAMES = [
    "key", "api_key", "apikey", "api-key", "token", "sig", "signature", "x-goog-api-key",
    "x-amz-signature", "subscription-key", "auth_token", "client_secret", "password",
    "x-api-key", "access_key", "code", "API-Key",
    "refresh_token", "id_token", "secret", "X-Goog-Signature",
    "session_token", "client_assertion", "passwd", "pwd", "passphrase", "password_confirmation",
    "confirm_password", "current_password", "new_password", "old_password", "private_key",
    "secret_key", "x-goog-credential",
]


@pytest.mark.parametrize("name", _NAMES)
def test_the_recorded_url_masks_the_parameter(name: str) -> None:
    url = f"https://h.example/v1?a=1&{name}={_VALUE}&b=2"
    assert _url_for_record(url) == f"https://h.example/v1?a=1&{name}={_MARK}&b=2"


@pytest.mark.parametrize("name", _NAMES)
def test_an_exception_message_masks_the_parameter(name: str) -> None:
    # urllib3 quotes the path and query alone, with no scheme or host.
    message = f"Max retries exceeded with url: /v1?{name}={_VALUE} (Caused by X)"
    assert redact_secrets_in_text(message) == (
        f"Max retries exceeded with url: /v1?{name}={_MARK} (Caused by X)"
    )


def test_stderr_of_a_capsule_is_scanned(tmp_path: Path) -> None:
    (tmp_path / "outputs").mkdir()
    stderr = tmp_path / "outputs" / "stderr.txt"
    stderr.write_text(f"401 for url 'https://h.example/v1?api-key={_VALUE}'\n")
    proof = SecretScannerV0(capsule_dir=tmp_path, run_id="01TEST").scan_and_redact()
    assert _VALUE not in stderr.read_text()
    assert [f["rule_id"] for f in proof["findings"]] == ["url-credential"]


@pytest.mark.parametrize(
    "text",
    [
        "GET /status?code=404 HTTP/1.1",
        "https://h.example/p?code=en-US&country=IT",
        "https://h.example/p?code=ERR_TIMEOUT",  # 11 characters
        "https://h.example/p?monkey=bananabananabanana",
        "https://h.example/p?keyword=transformers-for-hpc",
        "https://h.example/p?zipcode=1234567890123456",
        "https://h.example/p?max_tokens=4096000000",
        "https://h.example/p?cwd=/home/someone/project",
        "https://h.example/p?password_policy=at-least-12-characters",
        "https://h.example/p?public_key=" + _VALUE,
        "https://h.example/p?key={api_key}",
        "https://h.example/p?token=$NOVA_API_TOKEN",
        "https://h.example/p?key=short",
    ],
)
def test_what_is_no_url_credential_stays_in_text(text: str) -> None:
    assert redact_secrets_in_text(text) == text


def test_a_named_value_outside_a_url_is_no_url_credential() -> None:
    out = redact_secrets_in_text("password=" + _VALUE)
    assert out == "password=[REDACTED:named-secret-value]"


@pytest.mark.parametrize(
    "url",
    [
        "https://h.example/v1?code=404",
        "https://h.example/v1?code=en-US&zipcode=1234567890123456",
        "https://h.example/v1?keyword=transformers&max_tokens=5",
    ],
)
def test_what_is_no_url_credential_stays_in_the_record(url: str) -> None:
    assert _url_for_record(url) == url


def test_an_access_token_and_a_known_key_keep_their_rule_name() -> None:
    google = "AIza" + "B" * 35
    assert redact_secrets_in_text(f"/cb?access_token={_VALUE}") == (
        "/cb?access_token=[REDACTED:url-access-token]"
    )
    assert redact_secrets_in_text(f"/v1?key={google}") == "/v1?key=[REDACTED:google-api-key]"


def test_a_masked_value_is_not_masked_twice() -> None:
    once = redact_secrets_in_text(f"/v1?password={_VALUE}&x=1")
    assert redact_secrets_in_text(once) == once == f"/v1?password={_MARK}&x=1"


def test_a_chosen_password_is_hashed_with_the_process_key() -> None:
    import hashlib

    from novafabric.capture.secrets import _match_digest

    assert _match_digest("url-credential", _VALUE) != hashlib.sha256(_VALUE.encode()).hexdigest()


@pytest.mark.parametrize("name", ["sig", "refresh_token", "access_token", "code"])
def test_an_html_escaped_separator_is_read_too(name: str) -> None:
    """A URL copied out of an HTML page or an XML error separates with ``&amp;``."""
    value = _VALUE * 2
    url = f"https://h.example/v1?a=1&amp;{name}={value}&amp;b=2"
    # What the recorded URL keeps, finalize scans (``access_token`` has its own rule).
    recorded = redact_secrets_in_text(_url_for_record(url))
    assert value not in recorded
    assert recorded.endswith("&amp;b=2")
    masked = redact_secrets_in_text(f"<Error>/v1?a=1&amp;{name}={value}&amp;b=2</Error>")
    assert value not in masked
    assert masked.startswith("<Error>/v1?a=1&amp;") and masked.endswith("&amp;b=2</Error>")
