"""Credential shapes pack 0.15.11 added: prefixed vendor keys, webhook paths and two headers.

Every value is fake and built from pieces.
"""

from __future__ import annotations

import json

import pytest

from novafabric.capture.secrets import (
    redact_json_strings,
    redact_secrets_in_text,
    rules_newer_than,
)
from novafabric.support_bundle._redact import redact_line

_A = "Ab3dEf6hIj" * 8
_HEX = "0123456789abcdef" * 2

_KEYS = {
    "npm-token": "npm" + "_" + _A[:36],
    "pypi-token": "pypi-" + "AgE" + _A[:60],
    "databricks-token": "da" + "pi" + _HEX,
    "sendgrid-api-key": "SG" + "." + _A[:22] + "." + _A[:43],
    "google-oauth-client-secret": "GOC" + "SPX-" + _A[:28],
    "google-oauth-access-token": "ya29" + "." + _A[:60],
    "vault-token": "hvs" + "." + _A[:40],
    "age-secret-key": "AGE-SECRET-" + "KEY-1" + "QPZRY9X8GF2TVDW0S3JN54KHCE6MUA7L" * 2,
    "xai-api-key": "xai" + "-" + _A[:80],
    "openai-userless-key": "sk-" + "None-" + _A[:40],
}


@pytest.mark.parametrize("rule", sorted(_KEYS))
def test_a_bare_key_is_masked_in_a_capsule_and_in_a_bundle(rule: str) -> None:
    value = _KEYS[rule]
    assert redact_secrets_in_text(f"key {value} end") == f"key [REDACTED:{rule}] end"
    assert value not in redact_line(f"key {value} end")


@pytest.mark.parametrize(
    "before, secret, after, rule",
    [
        ("https://api.telegram.org/bot", "123456789:" + _A[:35], "/sendMessage",
         "telegram-bot-token"),
        ("https://hooks.slack.com/services/", "T000/B000/" + _A[:24], "",
         "webhook-url-secret"),
        ("https://discord.com/api/webhooks/", "1234567890/" + _A[:60], "",
         "webhook-url-secret"),
        ("Authorization: Basic ", "dXNlcjpwYXNz" + "d29yZA==", "", "basic-auth-header"),
        ("Cookie: ", "a=b; session=" + _A[:20], "", "cookie-header"),
        ("Set-Cookie: ", "sid=" + _A[:20] + "; Path=/; HttpOnly", "", "cookie-header"),
        ('curl --cookie "', "sid=" + _A[:20], '" http://h/', "cookie-header"),
        ("Cookie: ", 'session="' + _A[:20] + '"', "", "cookie-header"),
        ("Cookie: ", 'a="1"; my%20s=' + _A[:20], "", "cookie-header"),
        ('["cookie", "', "session=" + _A[:20], '"]', "cookie-header"),
        ('headers["Cookie"] = "', "session=" + _A[:20], '"', "cookie-header"),
        ('headers["Authorization"] = "Basic ', "dXNlcjpwYXNz" + "d29yZA==", '"',
         "basic-auth-header"),
        ("b'authorization', b'Basic ", "dXNlcjpwYXNz" + "d29yZA==", "'", "basic-auth-header"),
        ("https://discord.com/api/v10/webhooks/", "1234567890/" + _A[:60], "",
         "webhook-url-secret"),
    ],
)
def test_only_the_secret_part_is_replaced(
    before: str, secret: str, after: str, rule: str
) -> None:
    assert redact_secrets_in_text(before + secret + after) == f"{before}[REDACTED:{rule}]{after}"


_SESSION = "sid=" + _A[:20]


@pytest.mark.parametrize(
    "earlier",
    [
        "".join(f"c{i}=1; " for i in range(17)),
        "".join(f"c{i}=1; " for i in range(64)),
        "a=$x; ",
        "a=${SID}; ",
        "a={x}; ",
        "a=<your id>; ",
        "a=[1,2]; ",
        'consent={"ads":false}; ',
        'consent={"ads": false, "n": 1}; ',
        'consent=["a","b"]; ',
        'a="{x}"; ',
        "a=1; Secure; ",
    ],
    ids=[
        "17 short", "64 short", "shell variable", "braced variable", "braces", "angle brackets",
        "square brackets", "json", "spaced json", "json list", "quoted braces", "a name alone",
    ],
)
def test_a_cookie_is_found_after_any_earlier_part(earlier: str) -> None:
    out = redact_secrets_in_text(f"Cookie: {earlier}{_SESSION}")
    assert out == "Cookie: [REDACTED:cookie-header]"


def test_escaped_json_in_an_earlier_cookie_keeps_the_record_readable() -> None:
    cookie = 'consent={"ads":false}; ' + _SESSION
    out = redact_secrets_in_text(json.dumps({"Cookie": cookie, "n": 1}))
    assert json.loads(out) == {"Cookie": "[REDACTED:cookie-header]", "n": 1}


@pytest.mark.parametrize(
    "record",
    [
        {"Cookie": "a={", "content": "var x={}; token=abcdefghij"},
        {"Cookie": "a={", "content": "x}; y=abcdefghij"},
        {"content": "Cookie: a={\n", "k": "}; z=abcdefghij"},
    ],
)
def test_an_open_bracket_does_not_reach_into_the_next_string(record: dict[str, str]) -> None:
    line = json.dumps(record)
    assert "cookie-header" not in redact_secrets_in_text(line)


_BOT = "123456789:" + "AA" + _A[:32]


@pytest.mark.parametrize(
    "text", ["{}", "token {} end", 'sent "{}"', "bot_id={}", "key: {}\n", "%20{}"]
)
def test_a_telegram_token_on_its_own_is_masked(text: str) -> None:
    line = text.format(_BOT)
    out = redact_secrets_in_text(line)
    assert "[REDACTED:telegram-bot-token]" in out and _A[:32] not in out
    assert _A[:32] not in redact_line(line)


@pytest.mark.parametrize(
    "text",
    [
        "123456789:" + "Zz" + _A[:32],  # no ``AA``: only a Telegram URL says what it is
        "12345:" + "AA" + _A[:32],  # too short a number
        "123456789:" + "AA" + _A[:20],
        "sha256:" + _HEX * 2,
    ],
)
def test_other_number_and_text_pairs_are_no_telegram_token(text: str) -> None:
    assert "telegram" not in redact_secrets_in_text(text)


def test_a_header_in_a_structure_is_masked() -> None:
    held = {
        "Authorization": "Basic " + "dXNlcjpwYXNz",
        "headers": {"Cookie": "sid=" + _A[:20]},
        "argv": ["Basic " + "dXNlcjpwYXNz"],
    }
    assert redact_json_strings(held) == {
        "Authorization": "Basic [REDACTED:basic-auth-header]",
        "headers": {"Cookie": "[REDACTED:cookie-header]"},
        "argv": ["Basic [REDACTED:basic-auth-header]"],
    }
    line = json.dumps({"Authorization": held["Authorization"]})
    assert "dXNlcjpwYXNz" not in redact_secrets_in_text(line)


@pytest.mark.parametrize(
    "text",
    [
        "HTTP Basic authentication is used",
        "Authorization Basic Authentication",
        "cookie_secret_name = settings.cookie",
        "cookies = response.cookies",
        "cookie = request.cookies.get('x')",
        "Cookie: sid=${SID}",
        "Cookie: theme=dark",
        "Cookie: sid=$SID",
        "Cookie: sid={sid}",
        "Cookie: sid=<session-id>",
        "Cookie: sid={cookies['sid']}",
        "Cookie: a=${A}; b=${B}",
        "Cookie: theme=dark; lang=en",
        'Cookie: prefs={"theme": "dark"}; lang=en',
        "Set-Cookie: sid={session_id}; Max-Age=31536000; HttpOnly",
        "Set-Cookie: sid=${SID}; Domain=example.com; Path=/application/api",
        "Set-Cookie: sid=abc; Domain=example.com; Path=/",
        "set_cookie(key='session', value=token)",
        "npm_config_registry=https://registry.example",
        "the vault hvs.example",
    ],
)
def test_text_that_holds_no_credential_stays(text: str) -> None:
    assert redact_secrets_in_text(text) == text


def test_an_earlier_pack_is_compared_without_these_rules() -> None:
    newer = rules_newer_than("0.15.10")
    assert set(_KEYS) <= newer
    assert {"telegram-bot-token", "webhook-url-secret", "basic-auth-header",
            "cookie-header"} <= newer
    value = _KEYS["npm-token"]
    assert redact_json_strings({"cmd": value}, pack="0.15.10") == {"cmd": value}


# --- a password given to a command, and names no earlier rule reads ---

_PW = "S3cret" + "Pw0rdX"
_B64 = "dXNlcjpw" + "YXNzd29yZA=="


@pytest.mark.parametrize(
    "rule, before, secret, after",
    [
        ("curl-user-password", "curl -u alice:", _PW, " https://h.example/"),
        ("curl-user-password", "curl -sSu alice:", _PW, ""),
        ("curl-user-password", "curl -ualice:", _PW, ""),
        ("curl-user-password", "curl --proxy-user bob:", _PW, " x"),
        ("curl-user-password", 'curl -H "A: b; c" "https://h/?a=1&b=2" -u "alice:', _PW, '"'),
        ("curl-user-password", "curl https://h \\\n  -u alice:", _PW, ""),
        ("curl-user-password", '["curl", "-u", "alice:', _PW, '"]'),
        ("mysql-password", "mysql -h db -u root -p", _PW, " mydb"),
        ("mysql-password", "mysqldump -p'", _PW, "' db > x"),
        ("mysql-password", "mariadb-dump -uroot -p", _PW, ""),
        # Starts like an option of `find`, but is longer than it.
        ("mysql-password", "mysql -p", "rint" + _PW, " mydb"),
        ("pgpass-line", "localhost:5432:mydb:alice:", _PW, ""),
        ("pgpass-line", "*:*:*:alice:", _PW, ""),
        ("pgpass-line", "localhost:*:mydb:alice:", _PW, ""),
        ("pgpass-line", "db.example.internal:*:mydb:alice:", _PW, ""),
        ("pgpass-line", "10.0.0.5:*:*:alice:", _PW, ""),
        ("pgpass-line", "*:*:x:y:z\n*:6432:*:alice:", _PW, "\n"),
        ("env-secret-value", "DB_PASS=", _PW, ""),
        ("env-secret-value", "export SMTP_PASS='", _PW, "'"),
        ("env-secret-value", "MYSQL_PWD=", _PW, ""),
        ("env-secret-value", "APP_SIGNING_KEY=", _A[:40], ""),
        ("env-secret-value", "AccountKey=", _A + "==", ";EndpointSuffix=x"),
        ("docker-auth", '{"auths": {"r.example": {"auth": "', _B64, '"}}}'),
        ("docker-auth", '{"identitytoken": "', _A[:40], '"}'),
        ("npmrc-auth", "//registry.example/:_auth=", _B64, ""),
        ("npmrc-auth", "//registry.example/:_authToken=", _A[:36], ""),
    ],
)
def test_a_password_or_named_credential_is_masked(
    rule: str, before: str, secret: str, after: str
) -> None:
    text = before + secret + after
    assert redact_secrets_in_text(text) == f"{before}[REDACTED:{rule}]{after}"
    assert secret not in redact_secrets_in_text(json.dumps({"m": text}))


@pytest.mark.parametrize(
    "text",
    [
        # curl-user-password
        "docker run -u 1000:1000 img",
        "curl https://h/ && docker run -u 1000:1000 img",
        "curl -u $USER:$PASS https://h/",
        'curl -u "alice:${PASS}" x',
        "curl -u alice https://h/",
        "curl --user-agent x:y",
        "curl https://h | sort -u a:bcd",
        "git push -u origin:main",
        # mysql-password
        "mysql -h db -u root -p mydb",
        "docker run -p3306:3306 mysql",
        "docker run mysql:8 -p3306:3306",
        "mysql -u root -p$PW db",
        "mysql db && ssh -p2222 h",
        "find /var/lib/mysql -print",
        "find /var/lib/mysql -type f -printf '%s'",
        "find /var/lib/mysql -print0 | xargs -0 du",
        "find /etc/mysql -path '*/conf.d/*' -prune -o -perm -600 -print;",
        '["find", "/var/lib/mysql", "-print"]',
        "python -m tool -psecretvalue",
        # pgpass-line
        "main.py:1234:5:E501:too-long",
        "std.py:5432:12:E501: line too long",
        "a:b:c:d:e",
        "localhost:8080:x:y:zzzz",
        "arn:aws:secretsmanager:*:*:secret:prod/db",
        "arn:aws:iam:*:*:role:deployer",
        # env-secret-value
        "PWD=/home/alice/project",
        "BYPASS=abc123def",
        "FIRST_PASS=true",
        "TEST_PASS=123456",
        "DB_PASS=${DB_PASS}",
        "DB_PASS=$(cat /run/secrets/x)",
        "DB_PASS=/run/secrets/db1",
        "DB_PASS=vault:kv/db1",
        "DB_PWD=os.environ['X']",
        "db_pass = read_password()",
        "Set DB_PASS environment variable",
        "SIGNING_KEY=release-key",
        "AccountKey=<your-key>",
        # docker-auth
        '{"auth": "oauth2"}',
        '{"auth": "ClientCredential"}',
        '{"authorization_endpoint": "https://h/a1"}',
        # npmrc-auth
        "self._auth = HTTPBasicAuth(user, pw)",
        "_authToken = this.token1234567",
        "_auth=${NPM_AUTH}",
        "_authToken = undefined",
        # env-secret-value: what a build or test log says
        "LINT_PASS: PASSED",
        "LINT_PASS: PASSED.",
        "UNIT_TEST_PASS: Success",
        "E2E_PASS=Skipped",
        "SECOND_PASS: Running optimizer",
        "FIRST_PASS: Compiling the module.",
        "AccountKey: Optional",
    ],
)
def test_a_look_alike_is_not_taken_for_a_credential(text: str) -> None:
    assert redact_secrets_in_text(text) == text


def test_a_named_credential_in_a_structure_is_masked() -> None:
    held = {"DB_PASS": _PW, "auth": _B64, "_authToken": _A[:36], "AccountKey": _A + "=="}
    out = redact_json_strings(held)
    assert not any(value in json.dumps(out) for value in held.values())


def test_masking_a_pgpass_entry_twice_changes_nothing() -> None:
    """``*:5432:*:user:…`` once read the marker's own colons as another entry."""
    for entry in ("*:5432:*:alice:", "*:*:x:y:z\n*:5432:*:alice:"):
        once = redact_secrets_in_text(entry + _PW)
        assert once == entry + "[REDACTED:pgpass-line]"
        assert redact_secrets_in_text(once) == once
        assert redact_json_strings({"cmd": entry + _PW}) == {"cmd": once}


def test_a_binary_file_is_not_dropped_for_a_name_alone() -> None:
    from novafabric.capture.secrets import _DROP_RULES

    names = {str(rule["id"]) for rule in _DROP_RULES}
    assert not names & {"env-secret-value", "docker-auth", "npmrc-auth"}
    assert {"curl-user-password", "mysql-password", "pgpass-line"} <= names


# --- cookies given to curl or held as data, sshpass, and quoted passwords with spaces ---

_SPACED = _PW + " two words"


@pytest.mark.parametrize(
    "rule, before, secret, after",
    [
        ("curl-cookie", "curl -b '", "theme=1; sid=" + _A[:20], "' https://h.example/"),
        ("curl-cookie", "curl -b", "sid=" + _A[:20], " x"),
        ("cookie-jar", "cookies={'session': '", _A[:20], "'}"),
        ("cookie-jar", 'cookie = {"name": "sid", "value": "', _A[:20], '"}'),
        ("curl-user-password", "curl -u 'alice:", _SPACED, "' https://h.example/"),
        ("mysql-password", 'mysql -p"', _SPACED, '" shop'),
        ("sshpass-password", "sshpass -p ", _PW, " ssh u@h"),
        ("sshpass-password", "sshpass -v -P prompt -p", _PW, " ssh h"),
        ("sshpass-password", "sshpass -p '", _SPACED, "' ssh h"),
        ("env-secret-value", 'DB_PASS="', _SPACED, '"'),
    ],
)
def test_a_cookie_or_quoted_password_is_masked(
    rule: str, before: str, secret: str, after: str
) -> None:
    text = before + secret + after
    assert redact_secrets_in_text(text) == f"{before}[REDACTED:{rule}]{after}"
    assert secret not in redact_secrets_in_text(json.dumps({"m": text}))
    assert secret not in redact_line(text)


@pytest.mark.parametrize("indent", [None, 2])
def test_each_cookie_of_a_list_is_masked_and_the_json_keeps_its_shape(
    indent: int | None,
) -> None:
    jar = [{"name": "a", "value": "1", "domain": "x.example.com", "expires": -1},
           {"name": "sid", "value": _A[:20], "path": "/"},
           {"name": "t", "value": _A[20:40]}]
    out = json.loads(redact_secrets_in_text(json.dumps({"cookies": jar}, indent=indent)))
    mark = "[REDACTED:cookie-jar]"
    assert [entry["value"] for entry in out["cookies"]] == ["1", mark, mark]
    assert out["cookies"][0] == jar[0]


def test_each_cookie_of_an_object_is_masked() -> None:
    text = f"cookies={{'sid': '{_A[:20]}', 'csrf': '{_A[20:40]}', 'value': 'x'}}"
    mark = "[REDACTED:cookie-jar]"
    assert redact_secrets_in_text(text) == (
        f"cookies={{'sid': '{mark}', 'csrf': '{mark}', 'value': '{mark}'}}"
    )


@pytest.mark.parametrize(
    "text",
    [
        "the cookie name=sessionid is set",
        "curl -b cookies.txt https://h/",
        "curl -b 'theme=dark' x",
        "cookies = {'session': session_id}",
        "cookies={'sid': '${SID}'}",
        json.dumps({"cookies": [{"name": "theme", "value": "dark", "domain": "a.example.com"}]}),
        json.dumps({"cookies": {"domain": "a.example.com", "path": "/account/settings"}}),
        "sshpass -e ssh -p 2222 h",
        "sshpass -f file ssh -p2222 h",
        'sshpass -p "$PASSWORD" ssh h',
        'DB_PASS="" + password',
        'LINT_PASS="${STATUS} of run"',
    ],
)
def test_text_near_a_cookie_or_a_password_stays(text: str) -> None:
    assert redact_secrets_in_text(text) == text
