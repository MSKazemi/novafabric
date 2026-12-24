"""Issue #278 — a ``?token=`` value never reaches ``nova serve``'s logs.

The dashboard sends its token in the query string (``EventSource`` cannot set a
header), so a request line carries it. ``nova serve`` keeps uvicorn's access log
off; these tests pin the second layer: the redacting filter on uvicorn's loggers,
and that ``nova serve`` installs it before the server starts.
"""

from __future__ import annotations

import io
import logging
import time
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import patch
from urllib.parse import quote

import pytest

from novafabric.capture._url_params import RECORDED_CREDENTIAL_PARAMS
from novafabric.capture.secrets import redact_secrets_in_text
from novafabric.serve.log_redaction import (
    REDACTED,
    UVICORN_LOGGERS,
    TokenQueryRedactingFilter,
    install_token_redaction,
    redact_record,
    redact_token_query,
)

SECRET = "nf-secret-0123456789abcdef"
SECRET2 = "nf-second-secret-fedcba9876543210"


@pytest.fixture(autouse=True)
def _restore_record_factory() -> Iterator[None]:
    # install_token_redaction wraps the process-wide record factory; undo it per test.
    saved = logging.getLogRecordFactory()
    yield
    logging.setLogRecordFactory(saved)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (f"GET /api/runs/stream?token={SECRET}", f"GET /api/runs/stream?token={REDACTED}"),
        (f"/api/runs?limit=5&token={SECRET}&x=1", f"/api/runs?limit=5&token={REDACTED}&x=1"),
        (f"/topology/?token={SECRET}#tv5", f"/topology/?token={REDACTED}#tv5"),
        (f"/x?access_token={SECRET}", f"/x?access_token={REDACTED}"),
        (f"/x?TOKEN={SECRET}", f"/x?TOKEN={REDACTED}"),
        (f'"/x?token={SECRET}"', f'"/x?token={REDACTED}"'),
        (f"token={SECRET}", f"token={REDACTED}"),
        # Not accepted as URL credentials; redacted in case a client sends one anyway.
        (f"/x?api_key={SECRET}", f"/x?api_key={REDACTED}"),
        (f"/x?apikey={SECRET}&a=1", f"/x?apikey={REDACTED}&a=1"),
        (f"/x?API-Key={SECRET}", f"/x?API-Key={REDACTED}"),
        (f"/x?client_secret={SECRET}", f"/x?client_secret={REDACTED}"),
        (f"/x?password={SECRET}", f"/x?password={REDACTED}"),
        (f"/x?page_key={SECRET}", f"/x?page_key={REDACTED}"),
        # A percent-encoded name: the server decodes it to a credential's name.
        (f"/x?to%6Ben={SECRET}", f"/x?to%6Ben={REDACTED}"),
        (f"/x?a=1&%74%6F%6B%65%6E={SECRET}&b=2", f"/x?a=1&%74%6F%6B%65%6E={REDACTED}&b=2"),
        (f"/x?client%5Fsecret={SECRET}", f"/x?client%5Fsecret={REDACTED}"),
        (f"/x?pass%77ord={SECRET}", f"/x?pass%77ord={REDACTED}"),
        (f"/x?api%2Dkey={SECRET}", f"/x?api%2Dkey={REDACTED}"),
        (f"/x?page%5Fkey={SECRET}", f"/x?page%5Fkey={REDACTED}"),
        (f"/x?tick%65t={SECRET}#tv5", f"/x?tick%65t={REDACTED}#tv5"),
        (f"a=1;to%6Ben={SECRET}", f"a=1;to%6Ben={REDACTED}"),
        # A percent-encoded value of a named credential, its encoded "&" included.
        (f"/x?token=%41%26{SECRET}&x=1", f"/x?token={REDACTED}&x=1"),
        # A parameter encoded inside a value (a URL in a URL), or behind an encoded "=".
        (f"/x?next=%2Fy%3Ftoken%3D{SECRET}&a=1", f"/x?next={REDACTED}&a=1"),
        (f"/x?next=%252Fy%253Ftoken%253D{SECRET}", f"/x?next={REDACTED}"),
        (f"/x?q=1&u=token%3D{SECRET}", f"/x?q=1&u={REDACTED}"),
        (f"/x?token%3D{SECRET}", REDACTED),
    ],
)
def test_token_values_are_redacted(text: str, expected: str) -> None:
    assert redact_token_query(text) == expected
    assert SECRET not in redact_token_query(text)


@pytest.mark.parametrize("name", [
    "user[password]", "user%5Bpassword%5D", "auth[token]", "token[]", "token%5B0%5D",
    "a[b][client_secret]", "user%5bpass%77ord%5d", "user[session_token][0]",
])
def test_a_nested_name_goes_by_its_innermost_part(name: str) -> None:
    for before in ("/x?a=1&", "/x#", ""):
        assert redact_token_query(f"{before}{name}={SECRET}&b=2") == f"{before}{name}={REDACTED}&b=2"
    assert SECRET not in redact_token_query(f"/x?next=%2Fy%3Fuser%5Bpassword%5D%3D{SECRET}")


@pytest.mark.parametrize("name", RECORDED_CREDENTIAL_PARAMS)
def test_every_name_a_capsule_masks_is_redacted(name: str) -> None:
    assert redact_token_query(f"/x?a=1&{name}={SECRET}&b=2") == f"/x?a=1&{name}={REDACTED}&b=2"


@pytest.mark.parametrize("name", [
    "auth", "AUTH", "auth[]", "auth%5B0%5D", "au%74h", "key", "key[]", "key%5B%5D", "k%65y",
    "code", "code[0]", "c%6Fde",
])
@pytest.mark.parametrize("before", ["/x?", "/x?a=1&", "/x?a=1;", "/x#", "/x?a=1&amp;"])
def test_a_spelling_a_capsule_masks_is_redacted(before: str, name: str) -> None:
    line = f"{before}{name}={SECRET}&b=2"
    assert SECRET not in redact_secrets_in_text(line)  # the capsule's rule
    assert redact_token_query(line) == f"{before}{name}={REDACTED}&b=2"
    assert SECRET not in redact_token_query(f"/x?next=%2Fy%3F{name}%3D{SECRET}")


@pytest.mark.parametrize("name", ["key", "auth", "code", "key[]", "token"])
@pytest.mark.parametrize("before", ["/cb?", "/cb?a=1&", "/cb?a=1;", "/cb#", "/cb#a=1&"])
@pytest.mark.parametrize("rounds", [1, 2, 3])
def test_a_parameter_of_an_encoded_url_is_redacted(before: str, name: str, rounds: int) -> None:
    url = f"https://app.example{before}{name}={SECRET}&b=2"
    for _ in range(rounds):
        url = quote(url, safe="")
    assert redact_token_query(f"/x?next={url}&c=3") == f"/x?next={REDACTED}&c=3"
    assert redact_token_query(f"GET {url} 200") == f"GET {REDACTED} 200"


@pytest.mark.parametrize("name", [
    "token", "access_token", "key", "auth", "code", "key[]", "user[password]", "to%6Ben",
])
@pytest.mark.parametrize("before", [r"/x?a=1\u0026", r"/x?a=1\u0026b=2\u0026", r"\u0026"])
def test_a_parameter_after_a_json_escaped_ampersand_is_redacted(before: str, name: str) -> None:
    for head, tail in (('{"u":"', r'\u0026b=2"}'), ("", ""), ("", "&c=3")):
        shown = redact_token_query(f"{head}{before}{name}={SECRET}{tail}")
        assert shown == f"{head}{before}{name}={REDACTED}{tail}"


def test_a_value_ends_at_a_json_escaped_ampersand() -> None:
    kept = r"\u0026code=short\u0026page=a-long-page-name"
    assert redact_token_query(f"/x?token={SECRET}{kept}") == f"/x?token={REDACTED}{kept}"
    assert redact_token_query(rf"/x?a=1\u0026n=%2Fcb%26auth%3D{SECRET}") == rf"/x?a=1\u0026n={REDACTED}"
    # another escape does not
    assert redact_token_query(rf"/x?token=a\u0027\n{SECRET}") == f"/x?token={REDACTED}"


@pytest.mark.parametrize(("line", "expected"), [
    ("/x?token=it's-%s&b=2", "/x?token=%s&b=2"),
    ("/x?next=%%2Fcb%%26auth%%3Dit's-%s&b=2", "/x?next=%s&b=2"),
    ("'/x?token=%s' 200", "'/x?token=%s' 200"),
    ("{'u': '/x?token=%s', 'n': 1}", "{'u': '/x?token=%s', 'n': 1}"),
])
def test_an_apostrophe_does_not_end_a_value(line: str, expected: str) -> None:
    assert redact_token_query(line % SECRET) == expected % REDACTED


@pytest.mark.parametrize("name", ["key", "auth", "code"])
@pytest.mark.parametrize("before", ["/x?a=1&", "/x#"])
def test_an_encoded_equals_sign_does_not_hide_a_parameter(before: str, name: str) -> None:
    assert redact_token_query(f"{before}{name}%3D{SECRET}&b=2") == f"{before}{REDACTED}&b=2"


@pytest.mark.parametrize("url", [
    "/cb?a=1&key=short&code=ERR_TIMEOUT#key=tv5",
    f"/cb?a=1&filter[key]={SECRET}&author={SECRET}",
])
def test_what_is_kept_in_a_url_is_kept_in_an_encoded_one(url: str) -> None:
    for text in (url, f"/x?next={quote(url, safe='')}&c=3", "/x?q=key%3Dtenant-settings"):
        assert redact_token_query(text) == text


@pytest.mark.parametrize("text", [
    "/x?key=short&code=en-US&code=ERR_TIMEOUT",
    f"/x?filter[auth]={SECRET}&filter%5Bkey%5D={SECRET}&author={SECRET}&auth_type={SECRET}",
    "cache miss key=tenant-settings auth=basic-realm code=missing-capsule-manifest",
])
def test_what_a_capsule_keeps_is_kept(text: str) -> None:
    assert redact_secrets_in_text(text) == redact_token_query(text) == text


@pytest.mark.parametrize(
    "text",
    [
        "/api/runs?limit=5",
        "/x?tok=1",
        "/x?key=1",
        "/x?secretary=1",
        "/x?code=404",
        "/x?token_filter[status]=active",
        "/x?token_filter%5Bstatus%5D=active&filter[key]=name&ids[]=7",
        "/x?design=1&signature_count=2",
        "token=",
        "no query at all",
        "/x?to%6Ben=",
        "/x?n%61me=1",
        "/x?q=a%20b&r=100%",
        "/x?next=%2Fruns%3Flimit%3D5",
        "/x?input%5Ftokens=5",
    ],
)
def test_text_without_a_token_value_is_unchanged(text: str) -> None:
    assert redact_token_query(text) == text


def _capture(name: str) -> tuple[logging.Logger, list[str]]:
    lines: list[str] = []

    class _Collect(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            lines.append(self.format(record))

    target = logging.getLogger(name)
    target.handlers = [_Collect()]
    target.propagate = False
    target.setLevel(logging.INFO)
    return target, lines


@pytest.mark.parametrize("name", ["token", "access_token", "client_secret", "password"])
@pytest.mark.parametrize(
    ("before", "after"),
    [
        ("body '", "'"), ("['", "']"), ("b'", "'"), ("('", "', 1)"), ("'", "&grant_type=x'"),
        ("data='", "'"), ("data=b'", "'"), ("'grant=1&", "'"), ("it's '", "'"), ("''", "'"),
        ("%27", "%27"), ("'/a?x=1;", "'"),
    ],
)
def test_a_parameter_after_an_opening_quote_is_redacted(before: str, after: str, name: str) -> None:
    """The ``repr`` of a form body: the apostrophe opens it and is no part of the name."""
    out = redact_token_query(f"{before}{name}=Zx9kQ2mNp7Lw{after}")
    assert "Zx9k" not in out and "Q2mNp7Lw" not in out
    assert out.startswith(f"{before}{name}=[REDACTED]")


def test_an_encoded_parameter_before_an_apostrophe_and_a_plain_one_is_redacted() -> None:
    for text in ("#auth%3DZx9kQ2mNp7Lw@h'body=v", ";password%253DZx9kQ2mNp7Lw's/b=b'x'"):
        assert "Zx9k" not in redact_token_query(text)


@pytest.mark.parametrize(("before", "after"), [
    ("b'", "'"), ("'", "&grant_type=x'"), ('"', '"'), ("data='", "'"), ("%27", "%27"),
])
def test_an_oauth_code_that_opens_a_quoted_form_body_is_redacted(before: str, after: str) -> None:
    out = redact_token_query(f"{before}code=Zx9kQ2mNp7LwZx9kQ2mN{after}")
    assert out.startswith(f"{before}code=[REDACTED]") and "Zx9k" not in out


def test_an_often_plain_name_after_an_opening_quote_is_kept() -> None:
    """``key`` and ``auth`` count only as a URL parameter, a ``code`` when it is long and
    holds a digit: ``CONNECTION_REFUSED`` is none."""
    for text in ("b'code=E1234'", "'code=CONNECTION_REFUSED'", "x code=Zx9kQ2mNp7LwZx9kQ2mN",
                 "'key=tenant-settings'", "x='key=tenant-settings'", "b'auth=basic'"):
        assert redact_token_query(text) == text


def test_an_access_log_line_is_written_redacted(monkeypatch: pytest.MonkeyPatch) -> None:
    name = "novafabric.tests.access-redaction"
    target, lines = _capture(name)
    monkeypatch.setattr(target, "filters", [])
    install_token_redaction([name])
    # uvicorn's access-log call shape: positional args, status code as an int.
    target.info(
        '%s - "%s %s HTTP/%s" %d',
        "127.0.0.1:5555",
        "GET",
        f"/api/runs/stream?token={SECRET}",
        "1.1",
        200,
    )
    assert lines == [f'127.0.0.1:5555 - "GET /api/runs/stream?token={REDACTED} HTTP/1.1" 200']


def test_an_access_log_line_with_an_encoded_name_is_written_redacted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    name = "novafabric.tests.access-redaction-encoded"
    target, lines = _capture(name)
    monkeypatch.setattr(target, "filters", [])
    install_token_redaction([name])
    # uvicorn logs the query string as the client sent it, not decoded.
    # A neutral local value: code scanning reads a logged credential-like name as a real one.
    canary = "nf-canary-0123456789"
    target.info('"GET %s" %d', f"/api/runs/stream?to%6Ben={canary}", 401)
    assert lines == [f'"GET /api/runs/stream?to%6Ben={REDACTED}" 401']


def test_a_long_query_is_redacted_in_linear_time() -> None:
    # A request line is the client's to choose: many parameters must not make
    # the filter quadratic. Generous bound; the quadratic form takes far longer.
    for run in ("a%41=%41;" * 40_000, r"\u0026" * 60_000, "\\" * 200_000, "a'" * 100_000):
        text = f"/x?{run}&to%6Ben={SECRET}"
        started = time.perf_counter()
        assert SECRET not in redact_token_query(text)
        assert time.perf_counter() - started < 5


def test_the_message_and_mapping_args_are_redacted_too() -> None:
    f = TokenQueryRedactingFilter()
    rec = logging.LogRecord("x", logging.INFO, __file__, 1, f"ws /x?token={SECRET}", None, None)
    assert f.filter(rec) is True
    assert SECRET not in rec.getMessage()
    rec = logging.LogRecord(
        "x", logging.INFO, __file__, 1, "%(path)s", ({"path": f"?token={SECRET}"},), None
    )
    f.filter(rec)
    assert SECRET not in rec.getMessage()


def _record(msg: object, args: object) -> logging.LogRecord:
    return logging.LogRecord("x", logging.INFO, __file__, 1, msg, args, None)  # type: ignore[arg-type]


def test_a_token_in_the_format_string_keeps_the_record_formattable() -> None:
    # Review of #361: redacting the format string alone turned "token=%s" into
    # "token=[REDACTED]", which no longer consumes its arg; formatting raised and
    # logging printed the raw args to stderr.
    rec = _record("GET /x?token=%s HTTP/1.1", (SECRET2,))
    redact_record(rec)
    message = rec.getMessage()
    assert message == f"GET /x?token={REDACTED} HTTP/1.1"
    assert SECRET2 not in message


def test_an_unformattable_record_becomes_a_plain_redacted_string() -> None:
    rec = _record(f"/x?token={SECRET} %s %s", ("only-one",))
    redact_record(rec)
    message = rec.getMessage()  # must not raise
    assert SECRET not in message
    assert rec.args == ()


def test_nothing_secret_reaches_stderr_through_a_real_handler(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    name = "novafabric.tests.access-stderr"
    target = logging.getLogger(name)
    stream = io.StringIO()
    monkeypatch.setattr(target, "handlers", [logging.StreamHandler(stream)])
    monkeypatch.setattr(target, "filters", [])
    monkeypatch.setattr(target, "propagate", False)
    monkeypatch.setattr(logging, "raiseExceptions", True)
    target.setLevel(logging.INFO)
    install_token_redaction([name])
    target.info("ws /api/runs/stream?token=%s", SECRET2)
    target.info(f"GET /x?token={SECRET} %s %s", "only-one")
    out = stream.getvalue()
    err = capsys.readouterr().err
    assert f"token={REDACTED}" in out
    assert SECRET not in out + err
    assert SECRET2 not in out + err
    assert "Logging error" not in err
    assert len(out.splitlines()) == 2


def test_child_loggers_are_redacted_too(monkeypatch: pytest.MonkeyPatch) -> None:
    parent = "novafabric.tests.access-parent"
    child, lines = _capture(parent + ".child")
    monkeypatch.setattr(child, "filters", [])
    install_token_redaction([parent])
    child.info("GET %s", f"/x?token={SECRET}")
    assert lines == [f"GET /x?token={REDACTED}"]
    # A sibling whose name merely starts with the same text is not a child.
    sibling, sibling_lines = _capture(parent + "x")
    sibling.info("GET %s", f"/x?token={SECRET}")
    assert sibling_lines == [f"GET /x?token={SECRET}"]


def test_the_record_factory_is_wrapped_once(monkeypatch: pytest.MonkeyPatch) -> None:
    name = "novafabric.tests.factory-once"
    monkeypatch.setattr(logging.getLogger(name), "filters", [])
    install_token_redaction([name])
    first = logging.getLogRecordFactory()
    install_token_redaction([name])
    assert logging.getLogRecordFactory() is first


def test_install_is_idempotent(monkeypatch: pytest.MonkeyPatch) -> None:
    name = "novafabric.tests.access-idempotent"
    monkeypatch.setattr(logging.getLogger(name), "filters", [])
    install_token_redaction([name])
    install_token_redaction([name])
    filters = logging.getLogger(name).filters
    assert sum(isinstance(f, TokenQueryRedactingFilter) for f in filters) == 1


def test_nova_serve_installs_the_filter_before_uvicorn_starts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("fastapi")
    pytest.importorskip("uvicorn")
    from typer.testing import CliRunner  # noqa: PLC0415

    from novafabric.cli.main import app as nova_app  # noqa: PLC0415

    for name in UVICORN_LOGGERS:
        monkeypatch.setattr(logging.getLogger(name), "filters", [])
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    monkeypatch.delenv("NOVAFABRIC_CAPSULE_DIR", raising=False)
    caps = tmp_path / "runs"
    caps.mkdir()

    seen: dict[str, bool] = {}

    def _fake_run(*_args: object, **kwargs: object) -> None:
        for name in ("uvicorn.access", "uvicorn.error"):
            seen[name] = any(
                isinstance(f, TokenQueryRedactingFilter) for f in logging.getLogger(name).filters
            )
        seen["access_log_off"] = kwargs.get("access_log") is False

    with patch("uvicorn.run", side_effect=_fake_run):
        result = CliRunner().invoke(
            nova_app,
            ["serve", "--experimental", "--capsule-dir", str(caps), "--no-browser"],
        )
    assert result.exit_code == 0, result.output
    assert seen == {"uvicorn.access": True, "uvicorn.error": True, "access_log_off": True}
