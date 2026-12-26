"""Support-bundle redaction reads values, not only key names (review storage-backup-14).

``redact_value`` blanked a subtree only when its *key* named a secret, and the v3
credential value patterns ran only on log lines. A URL's userinfo was no pattern at
all. So ``database_url: postgresql://nova:hunter2@db/nova``, an OTLP endpoint with a
password, or a bare token under a neutral key shipped verbatim in
``config.redacted.yaml``, against ADR-0187 D2's "no credentials".
"""

from __future__ import annotations

import json
import time

import pytest

from novafabric.capture._url_params import RECORDED_CREDENTIAL_PARAMS
from novafabric.capture.secrets import redact_secrets_in_text
from novafabric.support_bundle._redact import (
    REDACTED,
    REDACTION_RULESET_VERSION,
    redact_line,
    redact_value,
)

CONFIG = {
    "self_tracing_endpoint": "https://otel:Sup3rS3cret@collector.internal:4318/v1/traces",
    "database_url": "postgresql://nova:hunter2@db/nova",
    "notes": ["provider said ghp_" + "A" * 36],
    "nested": {"upstream": "postgres://u:p@ss@word@db:5432/x"},
    "capsule_hash": "sha256:" + "ab" * 32,  # integrity values are preserved
    "run_id": "01HXAY7M5JZ8R7K4P9DPBYK2WX",
}


def test_credentials_under_ordinary_keys_are_redacted() -> None:
    out = redact_value(CONFIG)
    flat = repr(out)
    for secret in ("Sup3rS3cret", "hunter2", "ghp_", "ss@word", "p@ss"):
        assert secret not in flat
    assert out["database_url"] == f"postgresql://nova:{REDACTED}@db/nova"
    assert out["self_tracing_endpoint"].endswith("@collector.internal:4318/v1/traces")
    assert out["capsule_hash"] == CONFIG["capsule_hash"]
    assert out["run_id"] == CONFIG["run_id"]


# Built from two pieces so no scanner reads it as a real credential.
_PW = "NOTREAL" + "pw0rd"


@pytest.mark.parametrize("line", [
    "connecting to postgresql://nova:hunter2@db/nova failed",
    "export to https://otel:Sup3rS3cret@collector:4318 refused",
])
def test_log_lines_lose_url_passwords(line: str) -> None:
    assert "hunter2" not in redact_line(line) and "Sup3rS3cret" not in redact_line(line)


@pytest.mark.parametrize("url", [
    f"postgresql://us@er:{_PW}@db/nova",
    f"redis://me@corp.example:{_PW}@cache:6379/0",
    f"postgresql://nova:a/{_PW}@db/nova",
    f"postgresql+psycopg://do/main:{_PW}@db/nova",
    f"mysql://nova:a#{_PW}@db/nova",
])
def test_a_malformed_database_url_loses_its_password(url: str) -> None:
    shown = redact_line(f"connecting to {url} failed")
    assert _PW not in shown and shown.endswith(" failed")


@pytest.mark.parametrize("url", [
    "postgresql://me@db:5432/nova",
    "postgresql://db:5432/nova?sslmode=require",
    "http://us@er@host:8080/path",
])
def test_a_url_without_a_password_keeps_its_port(url: str) -> None:
    assert redact_line(url) == url


_DELIMITED = [f"{_PW}{c}{_PW}" for c in "/?#@:"] + [f"1234/{_PW}", f"/{_PW}", f"{_PW}/"]


@pytest.mark.parametrize("wrapped", [
    "{}", "connect to {} failed", '{"dsn": "{}"}', "dsn: {}", "DATABASE_URL='{}', retry",
])
@pytest.mark.parametrize("user", ["nova", "us@er", ""])
@pytest.mark.parametrize(("scheme", "passwords"), [
    ("https", _DELIMITED),
    *(
        (scheme, [*_DELIMITED, *(f"{_PW}{c}{_PW}" for c in (" ", "'", '"', "'/", '", "'))])
        for scheme in ("postgresql+psycopg", "mysql", "redis", "mongodb+srv", "amqps", "nats")
    ),
])
def test_no_part_of_an_unescaped_url_password_is_left(
    wrapped: str, user: str, scheme: str, passwords: list[str]
) -> None:
    for password in passwords:
        line = wrapped.replace("{}", f"{scheme}://{user}:{password}@db:5432/x?a=b")
        assert _PW not in redact_line(line), line.replace(_PW, "PW")


@pytest.mark.parametrize(("line", "shown"), [
    # Each rule alone would leave what the other one covers.
    (f'dsn: redis://nova:a"{_PW}@db/0', f"dsn: {REDACTED}@db/0"),
    (f"dsn: redis://nova:a'{_PW}@db/0", f"dsn: {REDACTED}"),
    (f"postgresql://db:5432/x?pwd=a@{_PW}", f"postgresql://db:5432/x?pwd={REDACTED}"),
    (f"redis://db:5432/x?db_pepper=a@{_PW}", f"redis://db:{REDACTED}"),
    # A long password, and a second line that is read on its own.
    ("redis://nova:" + f"{_PW}/" * 500 + "@db/0", f"redis://nova:{REDACTED}@db/0"),
    (f"redis://nova:{_PW}@db/0\nask a@b.example", f"redis://nova:{REDACTED}@db/0\nask a@b.example"),
])
def test_a_url_password_and_a_secret_name_are_masked_together(line: str, shown: str) -> None:
    assert redact_line(line) == shown


@pytest.mark.parametrize("line", [
    "GET http://api.example:8080/v1/runs?limit=5 200, asked by nova@corp.example",
    '{"url": "https://api.example:8443/v1", "user": "nova@corp.example"}',
    "GET https://registry.npmjs.org/@types/node 200",
    "cloning ssh://git@github.com:22/org/repo.git",
    "redis://cache:6379/0 refused, retry in 5 s",
    "nova@corp.example opened postgresql://db:5432/nova",
])
def test_an_ordinary_line_with_a_url_is_unchanged(line: str) -> None:
    assert redact_line(line) == line


def test_masking_a_long_line_of_urls_takes_linear_time() -> None:
    """Quadratic time would need hours here; the suite's timeout is the limit."""
    for unit in ("http://a:", "redis://a:", "redis://a: ", 'http://a:"/'):
        redact_line(unit * 100_000)


def test_a_url_without_a_password_is_unchanged() -> None:
    assert redact_line("https://user@host/path") == "https://user@host/path"
    assert redact_value({"u": "https://host:443/x"}) == {"u": "https://host:443/x"}


def test_the_ruleset_version_says_so() -> None:
    assert REDACTION_RULESET_VERSION == "v27"


@pytest.mark.parametrize(("line", "expected"), [
    ("GET /x?pass%77ord=" + _PW, f"GET /x?password={REDACTED}"),
    ("a=1&%70assword=" + _PW, f"a=1&password={REDACTED}"),
    ("GET /x?%74oken=" + _PW, f"GET /x?token={REDACTED}"),
    ("GET /x?n=1&%73ig=" + _PW, f"GET /x?n=1&sig={REDACTED}"),
    (
        "postgresql://db:5432/x?pass%77ord=a@" + _PW,
        f"postgresql://db:5432/x?password={REDACTED}",
    ),
])
def test_a_percent_encoded_secret_name_is_redacted(line: str, expected: str) -> None:
    assert redact_line(line) == expected
    assert redact_value({"u": line}) == {"u": expected}


@pytest.mark.parametrize("line", [
    "GET /x?application%5Fname=nova&n=%31",
    "GET /x?password%0A=1",
    "100% of the password rules ran",
])
def test_a_name_no_rule_goes_by_is_left_as_written(line: str) -> None:
    assert redact_line(line) == line


@pytest.mark.parametrize(("name", "shown"), [
    ("user%5Bpassword%5D", "user[password]"),
    ("user[password]", "user[password]"),
    ("user%5bpass%77ord%5d", "user[password]"),
    ("n=1&a[b][api_key]", "n=1&a[b][api_key]"),
    ("a%5Bsig%5D", "a[sig]"),
    ("token%5B%5D", "token[]"),
    ("password[0]", "password[0]"),
])
def test_a_nested_secret_parameter_is_redacted(name: str, shown: str) -> None:
    line = f"GET /x?{name}={_PW}&page=2 200"
    expected = f"GET /x?{shown}={REDACTED}&page=2 200"
    assert redact_line(line) == expected
    assert redact_line(expected) == expected
    assert redact_value({"u": line}) == {"u": expected}


@pytest.mark.parametrize("name", RECORDED_CREDENTIAL_PARAMS)
def test_every_name_a_capsule_masks_is_redacted(name: str) -> None:
    value = _PW * 2 + ",tail"  # over the 16 characters ``code`` needs
    forms = [name, name.upper()]
    if name not in ("code", "auth"):  # nested, a capsule keeps these two
        forms += [f"user[{name}]", f"user%5B{name}%5D"]
    for form in forms:
        shown = redact_line(f"GET /x?n=1&{form}={value} 200")
        assert _PW not in shown and shown.endswith(" 200"), form
        if name != "key":  # the key rule ends its value at a comma
            assert "tail" not in shown, form


@pytest.mark.parametrize("name", [
    "auth", "AUTH", "auth[]", "auth[0]", "auth%5B%5D", "au%74h", "au%74h%5B%5D", "code[]",
    "code%5B0%5D", "key[]", "key%5B%5D", "k%65y", "c%6fde",
])
@pytest.mark.parametrize("before", ["", "a=1&", "a=1;", "a=1&amp;"])
def test_a_spelling_a_capsule_masks_is_redacted(before: str, name: str) -> None:
    line = f"GET /x?{before}{name}={_PW * 2}&page=2 200"
    assert _PW not in redact_secrets_in_text(line)  # the capsule's rule
    shown = redact_line(line)
    assert _PW not in shown
    assert shown.startswith(f"GET /x?{before}") and shown.endswith(" 200")
    assert redact_line(shown) == shown


@pytest.mark.parametrize("name", [
    "author", "auth_type", "filter[auth]", "filter%5Bauth%5D", "auth[name]", "filter[code]",
])
def test_a_parameter_a_capsule_keeps_is_kept(name: str) -> None:
    line = f"GET /x?a=1&{name}={'plainvalue' * 2}&code[]=short 200"
    assert redact_secrets_in_text(line) == redact_line(line) == line


def _encoded(text: str, times: int) -> str:
    """*text* with its URL punctuation percent-encoded *times* times."""
    for _ in range(times):
        text = "".join(f"%{ord(c):02X}" if c in "%?&;#=[]/:@{}\"\\, " else c for c in text)
    return text


@pytest.mark.parametrize("times", [1, 2, 3, 6])
@pytest.mark.parametrize("before", ["?", "?a=1&", "?a=1;", "#", "?a=1&amp;"])
@pytest.mark.parametrize("name", [
    *RECORDED_CREDENTIAL_PARAMS, "ticket", "AUTH", "key[]", "auth[0]", "code[]", "user[password]",
])
def test_a_secret_parameter_in_an_encoded_url_is_redacted(
    name: str, before: str, times: int
) -> None:
    inner = _encoded(f"https://h/cb{before}{name}=", times)
    line = f"GET /x?next={inner}{_PW * 2}&page=2 200"
    expected = f"GET /x?next={inner}{REDACTED}&page=2 200"
    assert redact_line(line) == expected
    assert redact_line(expected) == expected
    assert redact_value({"u": line}) == {"u": expected}


@pytest.mark.parametrize(("line", "expected"), [
    # only one of the separator and the "=" is encoded
    ("/x?a=1&auth%3D{s}&b=2", "/x?a=1&auth%3D{r}&b=2"),
    (r"/x?a=1\u0026auth%3D{s}\u0026b=2", r"/x?a=1\u0026auth%3D{r}\u0026b=2"),
    ("/x?token%3d{s} 200", "/x?token%3d{r} 200"),
    ("/x?next=%2Fcb%26auth={s}&b=2", "/x?next=%2Fcb%26auth={r}&b=2"),
    # no separator: the names the key rule goes by
    ("/x?state=password%3D{s}", "/x?state=password%3D{r}"),
    ("sent password%3D{s} twice", "sent password%3D{r} twice"),
    # letters of the name are encoded too, also more often than the rest
    ("/x?next=%2Fcb%26au%74h%3D{s}", "/x?next=%2Fcb%26au%74h%3D{r}"),
    ("/x?next=%2Fcb%26%2561uth%3D{s}", "/x?next=%2Fcb%26%2561uth%3D{r}"),
    # an encoded "&" may be part of the value, so what follows it goes as well
    ("/x?next=%2Fcb%3Fsig%3D{s}%26{s}&b=2", "/x?next=%2Fcb%3Fsig%3D{r}&b=2"),
])
def test_a_partly_encoded_secret_parameter_is_redacted(line: str, expected: str) -> None:
    shown = expected.format(r=REDACTED)
    assert redact_line(line.format(s=_PW * 2)) == shown
    assert redact_line(shown) == shown


@pytest.mark.parametrize(("line", "expected"), [
    ("dsn%3Dpostgresql://u:a&{s}@h/x", "dsn%3D{r}@h/x"),
    ("/x?u=%26auth%3Dpostgresql://u:a#{s}@h/x", "/x?u=%26auth%3D{r}@h/x"),
])
def test_a_url_password_that_starts_in_an_encoded_parameter_is_masked_to_its_end(
    line: str, expected: str
) -> None:
    assert redact_line(line.format(s=_PW * 2)) == expected.format(r=REDACTED)


@pytest.mark.parametrize("line", [
    "/x?next=%2Fcb%3Fauthor%3Dnova-dev-team-one%26page%3D2",
    "/x?next=%2Fcb%3Fcode%3D404%26page%3Da-long-page-name",
    "/x?next=%2Fcb%253Fcode%253DIT%2526lang%253Den-US-and-more",
    "/x?next=%2Fcb%3Ffilter%5Bcode%5D%3Dplain%26filter%5Bauth%5D%3Dplainvalueplainvalue",
    "/x?next=%2Fcb%3Ftoken_filter%5Bstatus%5D%3Dactive",
    "/x?q=auth%3Dbasic",  # no separator before it, so it may be a search text
    "/x?next=%2Fcb%3Fa%3D1%26token",
    "/x?next=%2Fcb%3Fa%3D1%26token%3D",
    "100%25 of 26auth%3Dx and %zz",
])
def test_an_encoded_url_without_a_secret_parameter_is_kept(line: str) -> None:
    assert redact_line(line) == line


@pytest.mark.parametrize("run", [
    "%26" * 60_000, "%26a%3D" * 30_000, "%3Fcode%3Da" * 20_000, "?code%3Da" * 25_000,
    "%" + "25" * 100_000, "%26" + "%2541" * 40_000, "%26code%3D%25" * 20_000,
    "%26%" + "25" * 100_000 + "41%3Dx", "a%5B" * 50_000, r"\u0026a%3D" * 20_000,
])
def test_a_long_run_of_encoded_parameters_is_read_in_linear_time(run: str) -> None:
    started = time.perf_counter()
    assert redact_line(run) == run
    assert time.perf_counter() - started < 5.0


@pytest.mark.parametrize("times", [1, 2, 3, 6])
@pytest.mark.parametrize("name", ["password", "api_key", "Authorization", "client_secret", "DB_PWD"])
@pytest.mark.parametrize(("before", "value", "after"), [
    ('{"a":1,"', '"{s}"', ',"b":2}'),
    ('{"', '"{s}"', "}"),
    ('{"', '"{s} and, {{more}}: {s}"', ',"b":"c"}'),
    ('{"', r'"a\"{s}\\"', ',"b":"c"}'),  # an escaped quote does not end it
    ('{"', "17{s}", ',"b":2}'),
    ('{"', "17{s}", "}"),
])
def test_a_secret_in_encoded_json_is_redacted(
    before: str, value: str, after: str, name: str, times: int
) -> None:
    for colon in ('":', '": ', '" : '):
        head = f"GET /x?f={_encoded(before + name + colon, times)}"
        tail = f"{_encoded(after, times)}&page=2 200"
        line = head + _encoded(value.format(s=_PW * 2), times) + tail
        assert redact_line(line) == head + REDACTED + tail
        assert redact_value({"u": line}) == {"u": head + REDACTED + tail}
        assert redact_line(head + REDACTED + tail) == head + REDACTED + tail


@pytest.mark.parametrize(("line", "expected"), [
    # a browser leaves ":" and "," as they are, a form writes a space as "+"
    ("/x?f={{%22password%22:%22{s}%22,%22a%22:1}}", "/x?f={{%22password%22:{r},%22a%22:1}}"),
    ("/x?f={{%22pin_token%22:17{s},%22a%22:1}}", "/x?f={{%22pin_token%22:{r},%22a%22:1}}"),
    ("/x?f=%7B%22password%22%3A+%22{s}%22%7D", "/x?f=%7B%22password%22%3A+{r}%7D"),
    ("/x?f=%2522password%2522%253A%2B%2522{s}%2522%257D", "/x?f=%2522password%2522%253A%2B{r}%257D"),
    # encodeURIComponent leaves an apostrophe as it is
    ("/x?f=%22password%22%3A%22it's{s}%22%7D&b=2", "/x?f=%22password%22%3A{r}%7D&b=2"),
    # the text of a Python dict, and JSON inside a JSON string
    ("/x?f=%7B%27password%27%3A%20%27{s}%27%7D", "/x?f=%7B%27password%27%3A%20{r}%7D"),
    ("/x?f=%22%7B%5C%22password%5C%22%3A%5C%22{s}%5C%22%7D%22&b=2",
     "/x?f=%22%7B%5C%22password%5C%22%3A{r}&b=2"),
    # a list or an object, and a string that was cut off, go to the end of the parameter
    ("/x?f=%7B%22tokens%22%3A%5B%22a%22%2C%22{s}%22%5D%7D&b=2", "/x?f=%7B%22tokens%22%3A{r}&b=2"),
    ("/x?f=%7B%22secret%22%3A%7B%22a%22%3A%22{s}%22%7D%7D&b=2", "/x?f=%7B%22secret%22%3A{r}&b=2"),
    ("/x?f=%7B%22password%22%3A%22{s} 200", "/x?f=%7B%22password%22%3A{r} 200"),
])
def test_a_secret_in_partly_encoded_json_is_redacted(line: str, expected: str) -> None:
    shown = expected.format(r=REDACTED)
    assert redact_line(line.format(s=_PW * 2)) == shown
    assert redact_line(shown) == shown


@pytest.mark.parametrize("times", [1, 2, 3, 6])
@pytest.mark.parametrize("url", [
    "postgresql://nova:{s}@db:5432/nova", "redis://:{s}@h", "mysql+pymysql://u:{s}@h/x",
    "https://nova:{s}@git.example.org/r.git", "amqps://u:{s}@h/%2F",
])
def test_the_password_of_an_encoded_url_is_redacted(url: str, times: int) -> None:
    dest = _encoded(url.format(s="SLOT"), times).replace("SLOT", "{s}")
    line = f"GET /x?dest={dest}&page=2 200"
    expected = line.format(s=REDACTED)
    assert redact_line(line.format(s=_PW)) == expected
    assert redact_line(line.format(s=_encoded("p@s/s:" + _PW, 1).replace("%", "%25"))) == expected
    assert redact_line(expected) == expected
    assert redact_value({"u": line.format(s=_PW)}) == {"u": expected}


@pytest.mark.parametrize(("line", "expected"), [
    # Python's quote() leaves "/" as it is, other encoders leave ":" or "@"
    ("/x?u=postgresql%3A//u%3A{s}%40h/x", "/x?u=postgresql%3A//u%3A{r}%40h/x"),
    ("/x?u=postgresql:%2F%2Fu:{s}@h%2Fx", "/x?u=postgresql:%2F%2Fu:{r}@h%2Fx"),
    ("/x?u=postgresql://u%3a{s}%40h/x", "/x?u=postgresql://u%3a{r}%40h/x"),
    # as in a plain URL, the last "@" ends the password, which may hold anything
    ("/x?u=redis%3A%2F%2Fu%3Aa%40{s}%2Fb%40h", "/x?u=redis%3A%2F%2Fu%3A{r}%40h"),
    ("/x?u=redis%3A%2F%2Fu%3Ait's{s}%40h&b=2", "/x?u=redis%3A%2F%2Fu%3A{r}%40h&b=2"),
    ("/x?a=redis%3A%2F%2Fu%3A{s}%40h&b=redis%3A%2F%2Fv%3A{s}%40i",
     "/x?a=redis%3A%2F%2Fu%3A{r}%40h&b=redis%3A%2F%2Fv%3A{r}%40i"),
])
def test_the_password_of_a_partly_encoded_url_is_redacted(line: str, expected: str) -> None:
    shown = expected.format(r=REDACTED)
    assert redact_line(line.format(s=_PW)) == shown
    assert redact_line(shown) == shown


@pytest.mark.parametrize("line", [
    "/x?f=%7B%22author%22%3A%22nova%22%2C%22n%22%3A%5B1%2C2%5D%7D",
    "/x?f=%7B%22note%22%3A%22password%22%2C%22b%22%3A1%7D",
    "/x?f=%7B%22password%22%3A",
    "/x?f=%22token%22%20and%20more&b=%22password%22",
    "/x?next=https%3A%2F%2Fh%3A8080%2Fcb&mail=a%40b.example",
    "/x?next=https%3A%2F%2Fnova%40h%2Fcb",
    "/x?next=https%3A%2F%2Fh%2Fcb and u%3Ax%40h",
])
def test_encoded_json_and_urls_without_a_secret_are_kept(line: str) -> None:
    assert redact_line(line) == line


@pytest.mark.parametrize("run", [
    "%22" * 60_000, "%22a%22%3A" * 20_000, "%22a%22" + "+" * 200_000, "%22+++" * 40_000,
    "%22a%5C" * 30_000, "%5C" * 60_000, "%22%3A" * 30_000, "%3A%2F%2F" * 20_000,
    "%3A%2F%2Fu%3Ax" * 15_000, "%3A//" * 40_000, "%40" * 60_000, "%3A%2F%2Fu%3A%40" * 12_000,
    "%22password%22%3A" * 12_000, "%22password%22%3A%22%22" * 9_000,
])
def test_a_long_run_of_encoded_json_or_urls_is_read_in_linear_time(run: str) -> None:
    started = time.perf_counter()
    redact_line(run)
    assert time.perf_counter() - started < 5.0


_NESTED_VALUES = [
    [_PW], ["a", _PW, "b"], {"a": _PW}, {"a": [{"b": [_PW]}], "c": _PW}, [["a"], [_PW]],
    ["a]", _PW], ['a"]', _PW], ["a\\", "]", _PW], ["a\\"], [_PW, "it's]"], ["it's", "]'", _PW], [], {},
]


@pytest.mark.parametrize("value", _NESTED_VALUES)
@pytest.mark.parametrize("name", ["tokens", "api_keys", "client_secret", "db.passwords"])
def test_a_list_or_object_under_a_secret_key_is_redacted(name: str, value: object) -> None:
    record = {"a": 1, name: value, "b": [2]}
    shown = {"a": 1, name: "SLOT", "b": [2]}
    for dump in (json.dumps, repr, lambda v: json.dumps(v, indent=2)):
        expected = dump(shown).replace('"SLOT"', REDACTED).replace("'SLOT'", REDACTED)
        assert redact_line(dump(record)) == expected
        assert redact_line(expected) == expected
        assert redact_value({"m": dump(record)}) == {"m": expected}
    # the same JSON as the text of a JSON string, once and twice
    once, shown_once = json.dumps({"m": json.dumps(record)}), json.dumps({"m": json.dumps(shown)})
    assert redact_line(once) == shown_once.replace(r'\"SLOT\"', REDACTED)
    twice, shown_twice = json.dumps([once, 3]), json.dumps([shown_once, 3])
    assert redact_line(twice) == shown_twice.replace(r'\\\"SLOT\\\"', REDACTED)


@pytest.mark.parametrize("value", [
    _PW, "two words " + _PW, 'a"' + _PW, "a\\" + _PW, "it's " + _PW, " " + _PW, ", " + _PW,
    "'" + _PW, '"' + _PW, ";" + _PW + '"',
])
def test_a_secret_in_json_inside_a_json_string_is_redacted(value: str) -> None:
    text = json.dumps({"a": 1, "password": value, "b": 2})
    shown = json.dumps({"a": 1, "password": REDACTED, "b": 2})
    for _ in range(4):
        assert redact_line(text) == shown
        assert redact_line(shown) == shown
        text, shown = json.dumps({"m": text, "n": 3}), json.dumps({"m": shown, "n": 3})


@pytest.mark.parametrize("value", ["it's \"" + _PW, "C:\\", '"', "'"])
def test_a_secret_in_a_python_dict_inside_a_json_string_is_redacted(value: str) -> None:
    line = json.dumps({"m": repr({"password": value, "tokens": [value, _PW], "a": "b"})})
    shown = redact_line(line)
    assert _PW not in shown
    assert shown.endswith("""], 'a': 'b'}"}""".replace("]", REDACTED, 1))


@pytest.mark.parametrize(("line", "expected"), [
    ("tokens=('{s}', 1) ok", "tokens={r} ok"),
    ("api_keys: [{s}, b] ok", "api_keys: {r} ok"),
    ('{{"tokens": ["{s}", "b', '{{"tokens": {r}'),  # cut off
    ('{{"tokens": ["a", "{s}', '{{"tokens": {r}'),
    (r'{{"m": "{{\"tokens\": [\"{s}"}}', r'{{"m": "{{\"tokens\": {r}"}}'),
    (r'{{"m": "{{\"password\": \"{s}"}}', r'{{"m": "{{\"password\": \"{r}"}}'),
    (r'{{\"pin_token\": 12{s}, \"b\": 1}}', r'{{\"pin_token\": {r}, \"b\": 1}}'),
])
def test_a_partial_or_unquoted_structure_under_a_secret_key_is_redacted(
    line: str, expected: str
) -> None:
    shown = expected.format(r=REDACTED)
    assert redact_line(line.format(s=_PW)) == shown
    assert redact_line(shown) == shown


@pytest.mark.parametrize("line", [
    '{"authors": ["nova"], "a": {"b": [1]}}',
    r'{"m": "{\"note\": \"plain\", \"n\": [1]}"}',
    "see the token (below) and [this]",
    '"token": "", "a": "b"',
    r'{"m": "{\"token\": \"\", \"a\": 1}"}',
    'print("token=", value)',
])
def test_a_structure_under_another_key_is_kept(line: str) -> None:
    assert redact_line(line) == line


_BARE_KEYS = [
    "AKIA" + "ABCDEFGH12345678", "AIza" + "a1B2c" * 7, "glpat-" + "a1B2" * 6,
    "sk_live_" + "a1B2" * 6, "eyJ" + "hbGciOiJI." + "eyJ" + "zdWIiOiIx." + "c2lnbmF0dXJl",
]


_ESCAPES = [
    "%2F", "%3D", "%20", "%22", "%252F", "%25252f", r"\n", r"\t", r"\u0026", r"\u003d",
    # The text of Python bytes and strings, and of C and shell strings.
    r"\x00", r"\xff", r"\\x00", r"\a", r"\v", r"\0", r"\01", r"\012", r"\U0001f511",
    # A terminal colour or cursor sequence, raw and as a JSON or shell string writes it.
    "\x1b[0m", "\x1b[1;31m", "\x1b[2K", r"\u001b[32m", r"\x1b[0m", r"\033[0m", r"\33[0m", r"\e[1;31m",
]


@pytest.mark.parametrize("before", _ESCAPES)
@pytest.mark.parametrize("key", _BARE_KEYS)
def test_a_bare_key_right_after_an_escape_is_redacted(key: str, before: str) -> None:
    line = f"GET /x?p=a{before}{key}%2Fb"
    assert redact_line(line) == f"GET /x?p=a{before}{REDACTED}%2Fb"
    assert redact_line(f"id a{key[:4].lower()}x") == f"id a{key[:4].lower()}x"


@pytest.mark.parametrize("prefix", ["AKIA", "ASIA", "ABIA", "ACCA", "A3TX"])
@pytest.mark.parametrize("before", ["", "id=", "%2F", r"\x00", "\x1b[0m"])
def test_every_aws_key_id_a_capsule_masks_is_redacted(prefix: str, before: str) -> None:
    """The bundle knew two of the five kinds."""
    key = prefix + "QZ7XK2M4PZT3W6RN"
    assert key not in redact_secrets_in_text(f"{before}{key} used")
    assert redact_line(f"{before}{key} used") == f"{before}{REDACTED} used"
    for kept in (f"x{key} used", f"{key}A used", f"{key[:-1]} used", f"{prefix.lower()}{key[4:]}"):
        assert redact_line(kept) == kept


def test_a_key_shape_inside_a_longer_word_is_kept() -> None:
    for before in ("x2F", "%2FA", "un", "x00", r"\x00A", r"\x0", "u0026", "012", "[0m", r"\q"):
        assert redact_line(before + _BARE_KEYS[0]) == before + _BARE_KEYS[0]


@pytest.mark.parametrize("before", [b for b in _ESCAPES if not b.startswith("%")])
@pytest.mark.parametrize("scheme", ["Bearer", "Basic"])
def test_a_bearer_or_basic_credential_right_after_an_escape_is_redacted(
    scheme: str, before: str
) -> None:
    secret = "Zx9kQ2mN" + "p7LwZx9k"
    assert redact_line(f"b'a{before}{scheme} {secret}'") == f"b'a{before}{scheme} {REDACTED}'"
    kept = f"b'a{before}{scheme.lower()} auth'"
    assert redact_line(kept) == kept


@pytest.mark.parametrize("before", ["", "log ", "'", r"a\n", r"a\r\n", "\x1b[32m", r"\u001b[0m", "%20"])
@pytest.mark.parametrize(("line", "expected"), [
    ("Bearer password: {s} ok", "Bearer {r}: {r} ok"),
    ("Bearer access_token: {s} ok", "Bearer {r}: {r} ok"),
    ('bearer access_token="{s}" ok', 'bearer {r}"{r}" ok'),
    ("Bearer api_key='{s}' ok", "Bearer {r}'{r}' ok"),
    ("Bearer tokens: ['{s}'] ok", "Bearer tokens: {r} ok"),
    ("Bearer passwords: ['{s}'] ok", "Bearer {r}: {r} ok"),
    ("Bearer db.password%3D{s} ok", "Bearer {r}%3D{r} ok"),
    ("Bearer --password {s} ok", "Bearer {r} {r} ok"),
    ("Basic Password1: {s} ok", "Basic {r}: {r} ok"),
    ("Bearer Basic Password1={s} ok", "Bearer Basic Password1={r} ok"),
    ("Bearer username[password]={s} ok", "Bearer {r}[password]={r} ok"),
    # A word that takes the scheme for its value hides no credential.
    ("run --token Bearer {s} ok", "run --token {r} {r} ok"),
    ("Bearer {s}-Bearer {s} ok", "Bearer {r} {r} ok"),
    # The token ends as a key does; the name after it is not its value.
    ("Bearer zX9mytoken= password: {s} ok", "Bearer {r} {r} {r} ok"),
    ("Basic zX9mytoken== password: {s} ok", "Basic {r} {r} {r} ok"),
    ("Bearer {s}, Basic {s}, password={s} ok", "Bearer {r}, Basic {r}, password={r} ok"),
])
def test_a_secret_name_after_bearer_or_basic_still_names_its_value(
    line: str, expected: str, before: str
) -> None:
    secret = "Hunter" + "2pw81xy"
    out = redact_line(before + line.format(s=secret))
    assert out == before + expected.format(r=REDACTED)


@pytest.mark.parametrize("arrow", [
    "=>", "->", "-->", "==>", "~>", ":=", "==", "===", "→", "⇒", r"=\u003e", r"=\\u003E", "=&gt;",
])
@pytest.mark.parametrize(("line", "expected"), [
    ("db_password {a} {s}, x", "db_password {a} {r}, x"),
    ("password{a}{s} ok", "password{a}{r} ok"),
    ("{{:password {a} '{s}', :n {a} 1}}", "{{:password {a} '{r}', :n {a} 1}}"),
    ("'api_key' {a} 'my {s}' ok", "'api_key' {a} '{r}' ok"),
    ('{{\\"password\\"{a}\\"{s}\\"}}', '{{\\"password\\"{a}\\"{r}\\"}}'),
    ("tokens {a} ['{s}', '{s}'] ok", "tokens {a} {r} ok"),
    ("Bearer password {a} {s} ok", "Bearer {r} {a} {r} ok"),
    # The value of the first name is itself a name.
    ("mytoken {a} password: {s} ok", "mytoken {a} {r} {r} ok"),
    ("status {a} {s} ok", "status {a} {s} ok"),
])
def test_a_secret_after_an_arrow_is_redacted(line: str, expected: str, arrow: str) -> None:
    secret = "Hunter" + "2pw81xy"
    out = redact_line(line.format(a=arrow, s=secret))
    assert out == expected.format(a=arrow, r=REDACTED, s=secret)


@pytest.mark.parametrize(("line", "expected"), [
    ('["password"]=> string(15) "{s}" }}', '["password"]=> string(15) "{r}" }}'),
    ('["password"]=>string(15) "{s}"', '["password"]=>string(15) "{r}"'),
    ('["db_password"]=>  string(15) "my, {s}"', '["db_password"]=>  string(15) "{r}"'),
    (r'[\"password\"]=>\n  string(15) \"{s}\"', r'[\"password\"]=>\n  string(15) \"{r}\"'),
    ("'password' => string '{s}' (length=15)", "'password' => string '{r}' (length=15)"),
    ("password => string(15) \"{s}\"", "password => string(15) \"{r}\""),
    ('["a"]=> string(1) "x" ["token"]=> string(15) "{s}"', '["a"]=> string(1) "x" ["token"]=> string(15) "{r}"'),
])
def test_a_secret_in_a_php_dump_is_redacted(line: str, expected: str) -> None:
    secret = "Hunter" + "2pw81xy"
    assert redact_line(line.format(s=secret)) == expected.format(r=REDACTED)


@pytest.mark.parametrize("arrow", ["=>", "->", ":=", "=="])
@pytest.mark.parametrize("value", ["\"string 'a1' {}\"", "\"string(2) 'a1' {}\"", "'string \"a1\" {}'"])
def test_a_quoted_value_that_starts_like_a_php_type_is_redacted_whole(value: str, arrow: str) -> None:
    """PHP writes the type before the quote, so inside the quotes it is a part of the value."""
    secret = "Hunter" + "2pw81xy"
    out = redact_line(f"password {arrow} {value.format(secret)} n=1")
    assert out == f"password {arrow} {value[0]}{REDACTED}{value[0]} n=1"


@pytest.mark.parametrize("arrow", ["=>", "->", ":=", "=="])
@pytest.mark.parametrize("quote", ['"', "'"])
@pytest.mark.parametrize("dump", ["string {q}{s}{q} (length=13)", "string(13) {q}{s}{q}", " string(13) {q}my, {s}{q}"])
def test_a_php_dump_in_the_same_quotes_leaves_no_value(dump: str, quote: str, arrow: str) -> None:
    """The inner quote ends the outer value for a reader of quotes; the dump goes on after it."""
    secret = "Hunter" + "2pw81xy"
    line = f"password {arrow} {quote}{dump.format(q=quote, s=secret)}{quote} n=1"
    assert secret not in redact_line(line)
    assert redact_line(line).startswith(f"password {arrow} {quote}{REDACTED}")


@pytest.mark.parametrize("before", [
    f"{name}{separator}" for name in ("password", "--db-password", "'password'", ":password")
    for separator in ("=>", " => ", " -> ", " := ", " == ", " → ", "=", " = ", ": ")
] + ["[password] => ", "password->"])
@pytest.mark.parametrize("quote", ['"', "'"])
def test_a_quoted_value_that_starts_with_a_space_is_redacted(before: str, quote: str) -> None:
    secret = "Hunter" + "2pw81xy"
    for value in (f" {secret}", f"  my, {secret}", f"\t{secret}", f" +{secret}", f" {secret}\\{quote}x"):
        assert redact_line(f"a {before}{quote}{value}{quote} n=1") == f"a {before}{quote}{REDACTED}{quote} n=1"
    assert redact_line(f"a {before}{quote} {secret}") == f"a {before}{quote}{REDACTED}"  # cut off


@pytest.mark.parametrize("line", [
    'print("token => ", value)', 'x = "token => " + value + "."', "echo 'password -> ' . $x . '!'",
    '{"msg": "no token: " , "n": 1}', '{"msg": "no token = " }', 'log("password := " % value, "x")', 'token = " "',
])
def test_a_quote_that_ends_a_string_after_a_name_opens_no_value(line: str) -> None:
    assert redact_line(line) == line


@pytest.mark.parametrize("after", [
    'password=" {}"', "password => ' {}'", 'password: " {}', 'x "token= " password=" {}"',
    'password="{}"', 'password={{"a": "{}"}}', "password: {}", 'x password => "{}"',
])
def test_a_quote_read_as_an_opening_one_hides_no_name_after_it(after: str) -> None:
    secret = "Hunter" + "2pw81xy"
    for before in ('"token= " ', '"token => " if x else ', "'token: ' x "):
        assert secret not in redact_line(before + after.format(secret))


def test_a_name_in_brackets_and_every_cookie_before_an_arrow_are_redacted() -> None:
    for arrow in ("=>", "->", "→"):
        assert redact_line(f"    [password] {arrow} x9") == f"    [password] {arrow} {REDACTED}"
        assert redact_line(f'["password"]{arrow}"x9"') == f'["password"]{arrow}"{REDACTED}"'
        out = redact_line(f"Cookie {arrow} a=1; sid=x9")
        assert out in (f"Cookie {arrow} {REDACTED}", f"Cookie ={REDACTED}")


@pytest.mark.parametrize("run", [
    "password => " * 15_000, "password" + "=" * 90_000, "password" + "->" * 45_000, "token-" * 30_000,
    "Bearer password: " * 10_000, "Basic Password1=" * 10_000, "Bearer " + "token=" * 30_000,
    r"\x00" * 40_000, "\x1b[0m" * 40_000, r"\033[1;31m" * 15_000, r"\0" * 60_000,
    'token=" ' * 20_000, "token => ' a" * 15_000, "token=\" token=' " * 10_000, 'token="' + " " * 150_000,
    '["token"]=> string(5) ' * 7_000, "token=>" + r"\n" * 60_000,
    r"\x00AKIA" * 20_000, r"\nBearer " * 15_000, "\x1b[" + "0;" * 60_000,
])
def test_a_long_run_of_escapes_is_read_in_linear_time(run: str) -> None:
    started = time.perf_counter()
    redact_line(run)
    assert time.perf_counter() - started < 5


@pytest.mark.parametrize(("line", "expected"), [
    ("GET /x?token=it's-{s} 200", "GET /x?token={r} 200"),
    ("GET /x?sig=it's-{s}'t&page=2 200", "GET /x?sig={r}&page=2 200"),
    ("GET /x?user[password]=it's-{s}&page=2", "GET /x?user[password]={r}&page=2"),
    ("GET /x?user%5Bpassword%5D=it's-{s}&page=2", "GET /x?user[password]={r}&page=2"),
    ("GET /x?next=%2Fcb%26auth%3Dit's-{s}&page=2", "GET /x?next=%2Fcb%26auth%3D{r}&page=2"),
    ("password=it's-{s} ok", "password={r} ok"),
    ("run --password it's-{s} ok", "run --password {r} ok"),
    ("curl -u u:it's-{s} ok", "curl -u u:{r} ok"),
    # a quote around the text ends the value
    ("'GET /x?token={s}' 200", "'GET /x?token={r}' 200"),
    ("{{'url': '/x?token={s}', 'n': 1}}", "{{'url': '/x?token={r}', 'n': 1}}"),
    ("get('/x?sig={s}')", "get('/x?sig={r}')"),
    ("['password={s}']", "['password={r}']"),
    ("curl -u 'u:{s}' ok", "curl -u 'u:{r}' ok"),
])
def test_an_apostrophe_does_not_end_a_secret(line: str, expected: str) -> None:
    shown = expected.format(r=REDACTED)
    assert redact_line(line.format(s=_PW)) == shown
    assert redact_line(shown) == shown


@pytest.mark.parametrize("second", [
    "'secret\": Zx9kQ2mNp7Lw", "'(password=\"Zx9kQ2mNp7Lw\"", "'%2Fkey=\"Zx9kQ2mNp7Lw",
    "'%7B%22tokens = Zx9kQ2mNp7Lw", "'api_key: Zx9kQ2mNp7Lw", "'client_secret: 'Zx9kQ2mNp7Lw'",
    "'token=b'Zx9kQ2mNp7Lw'", "'db_password\\\": \\\"Zx9kQ2mNp7Lw\\\"",
])
@pytest.mark.parametrize("first", ["token=", "#tokens: ", "?auth=", "x[password]=", "--token "])
def test_a_secret_does_not_run_over_the_name_of_the_next(first: str, second: str) -> None:
    """With the name gone, nothing would say that the second value is a secret."""
    out = redact_line(first + _FAKE + second)
    assert _FAKE not in out and "Zx9kQ2mNp7Lw" not in out


@pytest.mark.parametrize("run", [
    "key:[" * 40_000, "key:[]" * 40_000, "key:" + "[" * 200_000, "key:['" * 30_000,
    r'key\":\"' * 30_000, "key" + "\\" * 200_000, "key:[" + "\\" * 200_000, "key=a'b" * 30_000,
    "?sig=a" + "'b" * 100_000, "?sig=a'" * 40_000, "[" * 200_000, "key:[" + '"' * 100_000,
])
def test_a_long_run_of_structures_or_apostrophes_is_read_in_linear_time(run: str) -> None:
    started = time.perf_counter()
    redact_line(run)
    assert time.perf_counter() - started < 5.0


@pytest.mark.parametrize("before", ["#", "/cb#a=1&", r"/x?a=1\u0026", r"/x\u0026", "/x?a[b]=/cb?",
                                    r"/x?filter[a]=1\u0026"])
@pytest.mark.parametrize("name", [
    "client_assertion", "sig", "auth[token]", "user[password]", "user%5Bpassword%5D", "token[]",
    "token%5B%5D", "pass%77ord", "user%5bpass%77ord%5d",
])
def test_a_parameter_after_any_separator_is_redacted(before: str, name: str) -> None:
    shown = redact_line(f"see {before}{name}={_PW} 200")
    assert _PW not in shown and shown.startswith(f"see {before}") and shown.endswith(" 200")
    assert redact_line(shown) == shown


@pytest.mark.parametrize("name", [
    "user%5Bpassword%5D", "auth%5btoken%5d", "a%5B0%5D%5Bsig%5D%5B%5D", "user%5Bpass%77ord%5D",
])
def test_the_first_parameter_of_an_encoded_body_is_redacted(name: str) -> None:
    assert redact_line(f"{name}={_PW}&page=2") == f"{name}={REDACTED}&page=2"


@pytest.mark.parametrize(("line", "expected"), [
    ("user[password]=x&a=1", f"user[password]={REDACTED}&a=1"),
    (r"user[password]=x\u0026a=1", rf"user[password]={REDACTED}\u0026a=1"),
    ("curl -d 'n[a][token][0]=x&c=2'", f"curl -d 'n[a][token][0]={REDACTED}&c=2'"),
    (f"user[password]={_PW}7", f"user[password]={REDACTED}"),  # alone, but it looks like a secret
    ("client_assertion=x", f"client_assertion={REDACTED}"),
    ("client_assertion=x&a=1", f"client_assertion={REDACTED}&a=1"),
    ("GET /x?client_assertion=x&page=2", f"GET /x?client_assertion={REDACTED}&page=2"),
    ('{"client_assertion": "x"}', f'{{"client_assertion": "{REDACTED}"}}'),
])
def test_a_form_body_needs_no_separator_before_its_first_parameter(
    line: str, expected: str
) -> None:
    assert redact_line(line) == expected
    assert redact_line(expected) == expected


@pytest.mark.parametrize("line", [
    "cfg[token]=load(x)",
    "cfg[token]=make_token2(x)",
    "mask[key]=bits&flag==1",
    "names[key]=value",
    "page[next_token]=" + "Zq9xLm4v" + "Tr8pKw2s",
    "client_assertion_type=urn:ietf:params:oauth:client-assertion-type:jwt-bearer",
    "status[code]=ok&a=1",
])
def test_code_that_looks_like_a_form_body_is_kept(line: str) -> None:
    assert redact_line(line) == line


@pytest.mark.parametrize("line", [
    "token_filter%5Bstatus%5D=active&ids%5B0%5D=8",
    "see #token_filter[status]=active",
    "environ[token] == value",
    r"/x?a=1\u0026code=IT\u0026lang=en-US-and-more",
])
def test_what_names_no_secret_after_the_new_separators_is_kept(line: str) -> None:
    assert redact_line(line) == line


@pytest.mark.parametrize("run", [
    "#" + "a[" * 100_000, "#a[b]" * 40_000, r"\u0026" * 30_000, r"\u0026a[b]" * 20_000,
    r"\u0026a%" * 25_000, "%5B0%5D" * 30_000, "%5Ba%5D" * 30_000, "%5B" * 60_000,
    "%5Btoken%5D%5B0%5D" * 10_000, "\\" * 200_000, "a[]" * 70_000, "a[b]=" * 40_000,
    " a[token]=b" * 20_000,
])
def test_a_long_run_of_the_new_forms_is_read_in_linear_time(run: str) -> None:
    started = time.perf_counter()
    assert redact_line(run) == run
    assert time.perf_counter() - started < 5.0


@pytest.mark.parametrize("line", [
    "GET /x?client=nova&assertion_type=jwt-bearer-value",
    "GET /x?design=abcdefgh12&significant=abcdefgh12",
    "GET /x?code=short",
])
def test_a_name_that_only_holds_a_listed_one_is_kept(line: str) -> None:
    assert redact_line(line) == line


@pytest.mark.parametrize("run", [
    "?" + "client_assertion" * 12_000, "&client_assertion" * 12_000, "?sig" * 50_000,
])
def test_a_long_run_of_listed_names_is_read_in_linear_time(run: str) -> None:
    started = time.perf_counter()
    assert redact_line(run) == run
    assert time.perf_counter() - started < 5.0


@pytest.mark.parametrize("line", [
    "GET /x?filter%5Bstatus%5D=active&ids[]=7&ids%5B0%5D=8",
    "GET /x?token_filter[status]=active",
    "GET /x?credentials[user]=nova",
    "GET /x?filter[code]=IT&filter%5Bcode%5D=IT",
    "GET /x?[]=1&]=2&[0]=3",
    "see items[password] and a[token] in the form",
])
def test_a_nested_parameter_with_another_innermost_name_is_kept(line: str) -> None:
    assert redact_line(line) == line


@pytest.mark.parametrize("run", [
    "?" + "a[" * 100_000, "?" + "[]" * 100_000 + "=x", "&a[b]=c" * 30_000, "?" + "]" * 200_000,
])
def test_a_long_run_of_brackets_is_read_in_linear_time(run: str) -> None:
    started = time.perf_counter()
    assert redact_line(run) == run
    assert time.perf_counter() - started < 5.0


@pytest.mark.parametrize("run", ["?" + "%" * 200_000, "?a%" * 60_000, "&%41" * 50_000])
def test_a_long_run_of_percent_escapes_is_read_in_linear_time(run: str) -> None:
    started = time.perf_counter()
    assert redact_line(run) == run
    assert time.perf_counter() - started < 5.0


@pytest.mark.parametrize(("line", "expected"), [
    ('{"password": "correct horse staple", "n": 3}', f'{{"password": "{REDACTED}", "n": 3}}'),
    ("db_password='correct horse; staple' retries=3", f"db_password='{REDACTED}' retries=3"),
    (r'secret="correct \"horse\" staple" ok', f'secret="{REDACTED}" ok'),
    ('client_secret: "correct horse staple', f'client_secret: "{REDACTED}'),  # cut off
    ('{"token": "", "n": "a b"}', '{"token": "", "n": "a b"}'),  # nothing to remove
    ("missing token: ', retrying'", "missing token: ', retrying'"),
])
def test_a_quoted_value_is_redacted_to_its_closing_quote(line: str, expected: str) -> None:
    assert redact_line(line) == expected


# Built from two pieces so no scanner reads it as a real credential.
_FAKE = "Zq9xLm4v" + "Tr8pKw2s"


@pytest.mark.parametrize("line", [
    f"NOVA_PII_PEPPER={_FAKE}",
    f"Server=db;UID=sa;PWD={_FAKE};",
    f"MYSQL_PWD={_FAKE}",
    f"running: nova push --token {_FAKE} now",
    f"mysqldump --password '{_FAKE} with spaces' db",
    f"argv=['--api-key', '{_FAKE}']",
    f'"args": ["--client-secret", "{_FAKE}"]',
    "POST https://hooks.slack.com/" + f"services/T0/B0/{_FAKE} failed",
    "https://discord.com/" + f"api/webhooks/123/{_FAKE}",
])
def test_ruleset_v9_secrets_are_redacted(line: str) -> None:
    out = redact_line(line)
    assert _FAKE not in out and "with spaces" not in out
    assert REDACTED in out


@pytest.mark.parametrize("line", [
    "nova login --token-file /etc/nova/t",
    "docker login --password-stdin registry.example",
    "nova push --token --verbose",
    "see https://hooks.slack.com/ for the docs",
    "the pepper is read from the environment",
])
def test_ruleset_v9_leaves_non_secrets_alone(line: str) -> None:
    assert redact_line(line) == line


def test_a_flag_value_in_an_argv_list_is_redacted() -> None:
    argv = ["nova", "--token", _FAKE, "--verbose"]
    assert redact_value({"argv": argv}) == {"argv": ["nova", "--token", REDACTED, "--verbose"]}


# Built from two pieces so no scanner reads them as real credentials.
_PROVIDER_KEYS = [
    "sk-" + "lf-" + "12345678-abcd-1234-abcd-123456789012",  # Langfuse secret key
    "pk-" + "lf-" + "12345678-abcd-1234-abcd-123456789012",
    "sk-" + "proj-" + "Ab1_" * 20,
    "sk-" + "svcacct-" + "Ab1-" * 20,
    "sk-" + "ant-" + "Ab1x" * 40,  # longer than the old upper bound
]


@pytest.mark.parametrize("key", _PROVIDER_KEYS)
def test_a_bare_provider_key_is_removed_in_full(key: str) -> None:
    """No key name and no header beside it: only the value rule can catch it."""
    assert redact_line(f"rejected {key} by server") == f"rejected {REDACTED} by server"


@pytest.mark.parametrize("text", ["task-lf-1", "sk-lf-short", "sk-proj-short"])
def test_text_that_only_looks_like_a_key_prefix_stays(text: str) -> None:
    assert redact_line(text) == text


@pytest.mark.parametrize("between", ["", "&b=1", "&b=1&c=it's", "\\u0026b=1", "%26b=1", ";b=1"])
@pytest.mark.parametrize("separator", ["&", "\\u0026", "%26", "%2526"])
@pytest.mark.parametrize("first", ["abc123de", "ab'c123de", "it's9k"])
@pytest.mark.parametrize("quote", ['"', "'", '\\"'])
def test_a_quoted_parameter_after_a_bare_secret_is_redacted(
    quote: str, first: str, separator: str, between: str
) -> None:
    """The bare value stopped at the quote, with ``password=`` already inside it."""
    line = f"token={first}{between}{separator}password={quote}Zx9kQ2mNp7Lw{quote} x=1"
    out = redact_line(line)
    assert "Zx9k" not in out and first not in out
    assert out.endswith(" x=1")


@pytest.mark.parametrize("line", ['{"m":"secret=YWJjZA==","n":"kept"}', '"token=ab&b=","n":"kept"'])
def test_a_quote_that_closes_the_text_opens_no_value(line: str) -> None:
    assert '"n":"kept"' in redact_line(line)


@pytest.mark.parametrize(("before", "after"), [
    ("b'", "'"), ("'", "&grant_type=x'"), ('"', '"'), ('\\"', '\\"'), ("data='", "'"),
])
def test_an_oauth_code_that_opens_a_quoted_form_body_is_redacted(before: str, after: str) -> None:
    code = "Zx9kQ2mNp7LwZx9kQ2mN"
    out = redact_line(f"{before}code={code}{after}")
    assert out.startswith(f"{before}code={REDACTED}") and "Zx9k" not in out
    # a short one, or one of letters only, is an error or status code
    for plain in (f"{before}code=E1234{after}", f"{before}code=CONNECTION_REFUSED{after}"):
        assert redact_line(plain) == plain


@pytest.mark.parametrize("unit", [
    "&a", "&a=", "%26a", "token=a&", "&key='", '&a="', "?a;", "'code=", "'code=a",
    "%22%3A.", "%22a%22%3A%22b", "%22a%22%3A.", "%22token%22%3A.", "a%22%3A%22%5C%22", "%27%3A",
    "'key", "'key=", "'token ", "token=a'", "'%22key",
])
def test_a_long_run_of_keys_is_read_in_linear_time(unit: str) -> None:
    """An open string under a key that is no secret was read to the end once per key."""
    text = "token=x" + unit * (100_000 // len(unit))
    started = time.process_time()
    redact_line(text)
    assert time.process_time() - started < 5.0
