"""A credential parameter is masked however its URL spells it.

An API can read ``key[]=``, ``k%65y=`` and ``a=1;key=`` as ``key=``, and some take the
credential as ``auth=``. Both places that mask by name are checked: the recorded request
URL and the ``url-credential`` / ``url-access-token`` rules for any other captured text.
"""

from __future__ import annotations

import json
import time

import pytest

from novafabric.capture._url_params import CREDENTIAL_PARAMS, RECORDED_CREDENTIAL_PARAMS, flat_name
from novafabric.capture.events import _url_for_record
from novafabric.capture.secrets import redact_secrets_in_text

_VALUE = "NOTREAL0" + "token1value"
_MARK = "[REDACTED:url-credential]"
_TOKEN_MARK = "[REDACTED:url-access-token]"


def _encoded(name: str, at: int, *, upper: bool = False) -> str:
    code = f"%{ord(name[at].upper() if upper else name[at]):02x}"
    return name[:at] + (code.upper() if upper else code) + name[at + 1:]


_SPELLED = [
    "auth", "AUTH", "auth[]", "key[]", "key%5B%5D", "key%5b0%5d", "key[0][1]", "code[]",
    "k%65y", "%6Bey", "%4B%45%59", "k%65y%5B%5D", "api%5Fkey", "x%2dapi%2Dkey", "c%6fde",
]
_PLAIN = [
    "author", "auth_type", "filter[key]", "filter%5Bkey%5D", "filter[auth]", "filter[code]",
    "key[name]", "monk%65y", "k%65yword", "k%66y", "[]", "%5B%5D",
]


@pytest.mark.parametrize("name", _SPELLED)
@pytest.mark.parametrize("before", ["", "a=1&", "a=1;", "a=1;b=;", "a[b]=1;c;", "a=1&amp;"])
def test_a_spelled_credential_is_masked(before: str, name: str) -> None:
    url = f"https://h.example/v1?{before}{name}={_VALUE}&b=2"
    masked = f"https://h.example/v1?{before}{name}={_MARK}&b=2"
    assert _url_for_record(url) == masked
    assert redact_secrets_in_text(url) == masked
    assert redact_secrets_in_text(masked) == masked
    message = f"Max retries exceeded with url: /v1?{before}{name}={_VALUE} (Caused by X)"
    assert _VALUE not in redact_secrets_in_text(message)
    assert _VALUE not in redact_secrets_in_text(json.dumps({"error": message}))


@pytest.mark.parametrize("name", _PLAIN)
@pytest.mark.parametrize("before", ["", "a=1&", "a=1;"])
def test_a_plain_parameter_is_kept(before: str, name: str) -> None:
    url = f"https://h.example/v1?{before}{name}={_VALUE}&b=2"
    assert _url_for_record(url) == url
    assert redact_secrets_in_text(url) == url


@pytest.mark.parametrize("name", RECORDED_CREDENTIAL_PARAMS)
def test_every_name_is_read_encoded_and_after_a_semicolon(name: str) -> None:
    for at, char in enumerate(name):
        if char.isdigit():
            continue
        for upper in (False, True):
            url = f"https://h.example/v1?a=1;{_encoded(name, at, upper=upper)}={_VALUE}"
            assert _VALUE not in redact_secrets_in_text(url), url
            assert _VALUE not in redact_secrets_in_text(_url_for_record(url)), url


def test_a_semicolon_in_a_credential_is_part_of_it() -> None:
    """Whether ``;`` separates is the server's choice, so all up to the next ``&`` goes."""
    url = f"https://h.example/v1?token={_VALUE};{_VALUE}&b=2"
    masked = f"https://h.example/v1?token={_MARK}&b=2"
    assert _url_for_record(url) == redact_secrets_in_text(url) == masked
    both = f"https://h.example/v1?a=1;token={_VALUE};key={_VALUE}&b=2"
    masked = f"https://h.example/v1?a=1;token={_MARK}&b=2"
    assert _url_for_record(both) == redact_secrets_in_text(both) == masked


@pytest.mark.parametrize("name", ["access_token", "acc%65ss_token"])
@pytest.mark.parametrize("before", ["", "a=1;"])
def test_an_access_token_keeps_its_rule_name(before: str, name: str) -> None:
    url = f"https://h.example/cb?{before}{name}={_VALUE}"
    masked = f"https://h.example/cb?{before}{name}={_TOKEN_MARK}"
    assert redact_secrets_in_text(url) == masked
    assert redact_secrets_in_text(_url_for_record(url)) == masked


@pytest.mark.parametrize("text", [
    "for (a = 1;key=nextElement9();) {}",  # code, no query
    "a && b;token=readTheToken1()",
    "&lt;b&gt;&nbsp;key=value-in-a-page1",  # an HTML entity is no parameter
    "Set-Cookie: a=1; auth=basic-realm1",
])
def test_a_semicolon_outside_a_query_starts_no_parameter(text: str) -> None:
    assert _MARK not in redact_secrets_in_text(text)


def test_flat_name() -> None:
    names = ["key", "key[]", "key[0][12]", "filter[key]", "key[a]", "[]", "[0]", "", "a]", "key[]x"]
    assert [flat_name(n) for n in names] == [
        "key", "key", "key", "filter[key]", "key[a]", "", "", "", "a]", "key[]x",
    ]


def test_the_shared_list_is_unchanged() -> None:
    """``auth`` is no name of the replay match key: that list needs a new key version."""
    assert set(RECORDED_CREDENTIAL_PARAMS) - set(CREDENTIAL_PARAMS) == {"auth"}


@pytest.mark.parametrize("unit", [
    ";", "a=1;", "=;", ";key", "a=1;key", "a=1;key=;", "a=1;k%65y", "key%5B%5D", "key[]",
    "?a=1;", "&a=1;b", "%6", "k%65", "a=1;user[token]", "a=1;%5Btoken%5D", "code=;", "a=1;key=[",
])
def test_the_work_is_linear(unit: str) -> None:
    text = "?a=1;" + unit * (200_000 // len(unit))
    started = time.process_time()  # not the wall clock: the machine may be busy
    redact_secrets_in_text(text)
    _url_for_record("https://h.example/v1" + text)
    assert time.process_time() - started < 5.0
