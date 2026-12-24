"""Credentials in a URL whose own punctuation is percent-encoded (pack 0.15.0).

Such a URL is the value of something else: a redirect target, a proxied request, a
database URL in a form. The two rules must mask what the plain rules mask in the same
text decoded, and no more: whole texts are percent-encoded too, prose about ``?token=``
among them.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from urllib.parse import quote

import pytest

from novafabric.capture import secrets
from novafabric.capture._url_params import (
    NESTED_CREDENTIAL_PARAMS,
    RECORDED_CREDENTIAL_PARAMS,
)
from novafabric.capture.secrets import (
    SecretScannerV0,
    redact_json_strings,
    redact_secrets_in_text,
)

SECRET = "hunter2x" + "Zq81mnbv"
PARAMETER = "[REDACTED:encoded-url-credential]"
PASSWORD = "[REDACTED:encoded-url-password]"


def _encoded(text: str, times: int) -> str:
    for _ in range(times):
        text = quote(text, safe="")
    return text


def _in_a_request(url: str, times: int) -> str:
    return f"GET /go?next={_encoded(url, times)}&page=2 200"


@pytest.mark.parametrize("times", [1, 2, 3])
@pytest.mark.parametrize("name", RECORDED_CREDENTIAL_PARAMS)
def test_a_parameter_is_masked_by_its_name(name: str, times: int) -> None:
    before, after = "https://h.example/cb?a=1&" + name + "=", "&b=2#top"
    line = _in_a_request(before + SECRET + after, times)
    assert redact_secrets_in_text(line) == (
        f"GET /go?next={_encoded(before, times)}{PARAMETER}{_encoded(after, times)}&page=2 200"
    )


@pytest.mark.parametrize("times", [1, 2, 3])
@pytest.mark.parametrize("name", NESTED_CREDENTIAL_PARAMS)
@pytest.mark.parametrize("form", ["user[{}]", "a[b][{}]", "user[{}][]", "user[{}][0]"])
def test_a_nested_parameter_counts_by_its_innermost_name(
    form: str, name: str, times: int
) -> None:
    before = "https://h.example/cb?" + form.format(name) + "="
    out = redact_secrets_in_text(_in_a_request(before + SECRET + "&b=2", times))
    assert out == f"GET /go?next={_encoded(before, times)}{PARAMETER}{_encoded('&b=2', times)}&page=2 200"


@pytest.mark.parametrize(
    ("line", "masked"),
    [
        # Upper and lower case, in the escapes and in the name.
        ("?n=%2fcb%3fTOKEN%3d{s}%26b%3d2", "?n=%2fcb%3fTOKEN%3d{m}%26b%3d2"),
        # After a fragment, with an index, as the first parameter.
        ("?n=cb%23access_token%3D{s}", "?n=cb%23access_token%3D{m}"),
        ("?n=cb%3Fkey%5B0%5D%3D{s}", "?n=cb%3Fkey%5B0%5D%3D{m}"),
        # Only the separator, or only the `=`, is encoded.
        ("?n=cb%26token={s}%26b=2", "?n=cb%26token={m}%26b=2"),
        ("?a=1&token%3D{s}&b=2", "?a=1&token%3D{m}&b=2"),
        ("?a=1&amp;token%3D{s}&amp;b=2", "?a=1&amp;token%3D{m}&amp;b=2"),
        (r"?a=1\u0026token%3D{s}\u0026b=2", r"?a=1\u0026token%3D{m}\u0026b=2"),
        # Plain brackets, with only the `=` or the separator encoded.
        ("/cb?token[]%3D{s}&b=2", "/cb?token[]%3D{m}&b=2"),
        ("/cb?a=1&key[0]%253D{s}", "/cb?a=1&key[0]%253D{m}"),
        ("/cb?user[password]%3D{s}&b=2", "/cb?user[password]%3D{m}&b=2"),
        ("/cb?user[password][]%3D{s}", "/cb?user[password][]%3D{m}"),
        ("?n=%26token[]%3D{s}%26b", "?n=%26token[]%3D{m}%26b"),
        ("?n=%26user[token]%3D{s}%26b", "?n=%26user[token]%3D{m}%26b"),
        ("?n=%26user%5BPassword%5D%3D{s}%26b", "?n=%26user%5BPassword%5D%3D{m}%26b"),
        # The first parameter of a form body that is itself a value.
        ("body=user%5Bpassword%5D%3D{s}%26b%3D2", "body=user%5Bpassword%5D%3D{m}%26b%3D2"),
        # An escaped character in the value, also one that would end it unescaped.
        ("?n=%26password%3Da%2526{s}%2523z%26b", "?n=%26password%3D{m}%26b"),
        ("?n=%26password%3D%253E{s}%26b", "?n=%26password%3D{m}%26b"),
        ("?n=%26password%3D%C3%A9{s}%26b", "?n=%26password%3D{m}%26b"),
        # A plain end wins over an encoded one that is not there.
        ("?n=%26token%3D{s} HTTP/1.1", "?n=%26token%3D{m} HTTP/1.1"),
        ('"?n=%26token%3D{s}", 1', '"?n=%26token%3D{m}", 1'),
    ],
)
def test_other_spellings_of_a_parameter(line: str, masked: str) -> None:
    assert redact_secrets_in_text(line.replace("{s}", SECRET)) == masked.replace("{m}", PARAMETER)


@pytest.mark.parametrize("times", [1, 2, 3])
@pytest.mark.parametrize(
    "scheme", ["postgresql", "mysql+pymysql", "redis", "mongodb+srv", "amqps", "https"]
)
@pytest.mark.parametrize("user", ["nova", "", "a.b-c", "user%40corp"])
def test_a_url_password_is_masked(user: str, scheme: str, times: int) -> None:
    before, after = f"{scheme}://{user}:", "@db.example:5432/nova?sslmode=require"
    for password in (SECRET, "p@" + SECRET, SECRET + ":x", quote("a/b?c#" + SECRET, safe="")):
        line = _in_a_request(before + password + after, times)
        assert redact_secrets_in_text(line) == (
            f"GET /go?next={_encoded(before, times)}{PASSWORD}{_encoded(after, times)}&page=2 200"
        )


def test_a_password_next_to_a_masked_user_name_or_with_plain_slashes() -> None:
    for before in ("n=postgresql%3A//u%3A", "n=s3%3A%2F%2F[REDACTED:aws-access-key-id]%3A"):
        assert redact_secrets_in_text(before + SECRET + "%40h") == before + PASSWORD + "%40h"


@pytest.mark.parametrize(
    "url",
    [
        # `quote(url, safe=":/")`, and the same encoded once more.
        "https://us:{}%40db.example/x", "postgresql://us:{}%40db.example", "https://us:{}%2540h",
        "/go?next=https://us:{}%40h/x&p=2",
        # The `@`, and the colon, left as they are.
        "https%3A%2F%2Fus%3A{}@db.example", "n=redis%3A%2F%2F%3A{}@h%2F0",
        "https%3A%2F%2Fus:{}@h", "https%3A%2F%2Fus:{}%40h",
    ],
)
def test_a_password_in_a_partly_encoded_url_is_masked(url: str) -> None:
    for password in (SECRET, "p:" + SECRET, "[" + SECRET):
        out = redact_secrets_in_text(url.format(password))
        assert out == url.format(PASSWORD)
        assert redact_secrets_in_text(out) == out


def test_an_escaped_at_in_a_plain_url_is_one_finding(tmp_path: Path) -> None:
    line = json.dumps({"dsn": f"postgresql://nova:a%40{SECRET}@db.example/x"})
    (tmp_path / "tool-calls.jsonl").write_text(line + "\n", encoding="utf-8")
    proof = SecretScannerV0(tmp_path, "01HZZZZZZZZZZZZZZZZZZZZZZZ").scan_and_redact()
    assert [f["rule_id"] for f in proof["findings"]] == ["url-password"]


KEPT = {
    "a-plain-port-and-a-query": "http://h.example:8080/a?m=b%40c",
    "a-plain-port-in-a-list": "http://h.example:8080, http://h.example:8081 b%40c",
    "a-plain-user-only": "ssh://git@github.com:org/repo%40v1",
    "a-plain-image-reference": "docker://img:tag%40sha256%3Aabc",
    "an-encoded-image-reference-with-a-plain-at": "docker%3A%2F%2Fimg%3Atag@sha256:abc",
    "a-starred-password-and-a-plain-at": "https%3A%2F%2Fu%3A***@h",
    "a-status-with-an-index": "?token_filter[status]%3Dabcdefghijk",
    "an-index-in-code": "x = cfg[token] %3D abcdefghijk",
    "a-short-value": "?n=%26key%3Dshort",
    "a-short-code": "?n=%26code%3DERR_TIMEOUT%26b%3D1",
    "an-escape-counts-once": "?n=%26code%3Dab%27cd%27ef%27gh%26b",
    "another-name": "?n=%26author%3Dsomebodyelse",
    "a-longer-name": "?n=%26max_token%3Dsomebodyelse",
    "a-name-in-a-list": "?labelSelector=key%3Dsomevalue12",
    "a-nested-key": "?n=%26filter%5Bkey%5D%3Dabcdefghijk",
    "a-nested-status": "?n=%26token_filter%5Bstatus%5D%3Dabcdefghijk",
    "a-placeholder": "?n=%26token%3D%7Btoken%7Dabcdefgh",
    "a-plain-placeholder": "?n=%26token%3D{token}abcdefgh",
    "an-angle-placeholder": "?n=%26token%3D%3Cyour-token-here%3E",
    "a-port-and-a-path": "?n=https%3A%2F%2Fh%3A8080%2Fa%40b",
    "a-port-and-a-query": "?n=https%3A%2F%2Fh%3A8080%3Fm%3Da%40b",
    "a-user-only": "?n=ssh%3A%2F%2Fgit%40github.com%2Fa%2Fb",
    "an-ipv6-host": "?n=http%3A%2F%2F%5B%3A%3A1%5D%3A8080%2Fa%40b",
    "an-image-reference": "?i=docker%3A%2F%2Fimg%3Atag%40sha256%3Aabc",
    "a-starred-password": "?n=https%3A%2F%2Fu%3A%2A%2A%2A%40h",
    # Whole texts, encoded: their spaces and quotes end a value.
    "prose": quote("`?token=` is refused on every route", safe=""),
    "prose-with-an-ellipsis": quote("such as `?token=…`, or `&key=…`, are refused", safe=""),
    "prose-twice": _encoded("`?token=` is refused on every route", 2),
    "code": quote('cfg[token]=make_token2(x), "%s://%s" % (a, b)', safe=""),
    "a-template": quote('f"{scheme}://nova:{password}@db"', safe=""),
}


@pytest.mark.parametrize("case", sorted(KEPT))
def test_text_that_holds_no_credential_is_kept(case: str) -> None:
    assert redact_secrets_in_text(KEPT[case]) == KEPT[case]


def test_masked_text_is_not_masked_again() -> None:
    for url in (f"https://u:{SECRET}@h/cb?token={SECRET}&b=1", f"redis://:{SECRET}@h"):
        for times in (1, 2, 3):
            once = redact_secrets_in_text(_in_a_request(url, times))
            assert SECRET not in once
            assert redact_secrets_in_text(once) == once


@pytest.mark.parametrize("marker", ["url-password", "encoded-url-password"])
def test_a_marker_that_was_encoded_is_no_password(marker: str) -> None:
    line = _in_a_request(f"https://u:[REDACTED:{marker}]@h/", 1)
    assert redact_secrets_in_text(line) == line


def test_a_provider_key_keeps_its_own_name() -> None:
    key = "gh" + "p_" + "aB3dE5fG7h" * 3 + "Kl9mN1"
    line = _in_a_request("https://h/cb?token=" + key, 1)
    assert redact_secrets_in_text(line) == line.replace(key, "[REDACTED:github-token]")


def test_a_capsule_is_masked_and_its_digests_are_keyed(tmp_path: Path) -> None:
    """Both values can be ones a person chose, so a plain digest could be guessed."""
    line = _in_a_request(f"https://u:{SECRET}@h/cb?token={SECRET}2&b=1", 1)
    log = tmp_path / "tool-calls.jsonl"
    log.write_text(json.dumps({"url": line}) + "\n", encoding="utf-8")
    proof = SecretScannerV0(tmp_path, "01HZZZZZZZZZZZZZZZZZZZZZZZ").scan_and_redact()
    assert SECRET not in log.read_text(encoding="utf-8")
    assert {str(f["rule_id"]) for f in proof["findings"]} == {
        "encoded-url-credential", "encoded-url-password",
    }
    assert {"encoded-url-credential", "encoded-url-password"} <= secrets._GUESSABLE_RULES


@pytest.mark.parametrize("ensure_ascii", [True, False])
def test_the_stored_line_and_the_structure_are_masked_alike(ensure_ascii: bool) -> None:
    """Replay masks the live arguments as a structure and compares them with the stored line."""
    for end in ("", " é", "\n", '"', "\\x", "&b=2"):
        for url in (f"https://u:{SECRET}@h/cb?token={SECRET}&b=1", f"/cb?key={SECRET}"):
            arguments = {"url": _in_a_request(url, 1).split(" 200")[0] + end}
            line = redact_secrets_in_text(json.dumps(arguments, ensure_ascii=ensure_ascii))
            assert SECRET not in line
            assert json.loads(line) == redact_json_strings(arguments)


@pytest.mark.parametrize("start", ["", "a%3A%2F%2Fu%3A", "%26token%3D", "%26a%5B"])
@pytest.mark.parametrize(
    "unit",
    ["%26", "%26token%3D", "%26token%3Dabc", "%26a%5Bb%5D", "%26a%5B", "=a.a", "a%3A%2F%2F",
     "a%3A%2F%2Fb%3A", "%25", "25", "%26code%3Dabcdefg", "%40", "%3A", "[REDACTED:a]", "%2A",
     "%C3", "://", "://a:", "?token[]", "&a[b]", "[", "@", "://a:b%40"],
)
def test_the_work_is_bounded(unit: str, start: str) -> None:
    """About 15 ms for 200 KB of any of these; quadratic work would take minutes."""
    text = start + unit * (200_000 // len(unit))
    patterns = [r["pattern"] for r in secrets._RULES if str(r["id"]).startswith("encoded-")]
    assert len(patterns) == 2
    began = time.process_time()
    for pattern in patterns:
        for _ in pattern.finditer(text):
            pass
    assert time.process_time() - began < 5
