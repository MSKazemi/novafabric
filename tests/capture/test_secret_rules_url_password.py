"""The ``url-password`` rule: ``scheme://user:password@host`` in captured text.

Only the password is replaced; the scheme, user and host stay readable.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from pathlib import Path

import pytest

from novafabric.capsule.comments import gate_comment_body
from novafabric.capture.secrets import (
    _RULES,
    SecretScannerV0,
    redact_json_strings,
    redact_secrets_in_text,
    scan_text_rule_ids,
)
from novafabric.otel.content_bridge import redact_text

_PW = "hunter2pw"
_MARK = "[REDACTED:url-password]"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (f"postgresql://nova:{_PW}@db:5432/nova", f"postgresql://nova:{_MARK}@db:5432/nova"),
        (f"redis://:{_PW}@cache:6379/0", f"redis://:{_MARK}@cache:6379/0"),
        (f"HTTPS://alice:{_PW}@gw.example/v1?x=1", f"HTTPS://alice:{_MARK}@gw.example/v1?x=1"),
        ("mongodb+srv://u:p%40ss@cluster/db", f"mongodb+srv://u:{_MARK}@cluster/db"),
        (f"amqp://u:p@ss:{_PW}@mq/vh", f"amqp://u:{_MARK}@mq/vh"),  # the last @ wins
        (f"smtp://me@mail.example:{_PW}@smtp.example",
         f"smtp://me@mail.example:{_MARK}@smtp.example"),
        (f"mysql://u:it's{_PW}@h/d", f"mysql://u:{_MARK}@h/d"),
        (f'{{"dsn": "postgres://u:{_PW}@h/d"}}', f'{{"dsn": "postgres://u:{_MARK}@h/d"}}'),
        (json.dumps({"c": f"DSN=\npostgres://u:pässwörd{_PW}@h/d\n"}),
         json.dumps({"c": f"DSN=\npostgres://u:{_MARK}@h/d\n"})),
        (f"git clone https://x:{_PW}@git.example/r.git and https://y:{_PW}2@git.example/s",
         f"git clone https://x:{_MARK}@git.example/r.git and https://y:{_MARK}@git.example/s"),
    ],
)
def test_the_password_alone_is_redacted(text: str, expected: str) -> None:
    assert redact_secrets_in_text(text) == expected
    assert "url-password" in scan_text_rule_ids(text)
    assert redact_secrets_in_text(expected) == expected
    assert "url-password" not in scan_text_rule_ids(expected)


@pytest.mark.parametrize(
    "text",
    [
        "postgresql://nova@db:5432/nova",
        "postgresql://db/nova?user=nova",
        "https://gw.example:8443/v1/chat",
        "http://localhost:8080/users/a@b.example",
        "http://localhost:8080?mail=a@b.example",
        "http://localhost:3000#frag@x",
        "http://[::1]:8080/v1",
        "git+ssh://git@git.example:org/repo.git",
        '{"url":"http://localhost:8080","mail":"a@b.example"}',
        json.dumps({"c": "serve on http://localhost:8080\n@app.route"}),
        "<http://localhost:8080><a@b.example>",
        "see http://localhost:8080 then write to a@b.example",
        "redis://user:@cache:6379/0",
        "postgresql://nova:***@db/nova",
        "postgresql://nova:[REDACTED]@db/nova",
        "mailto:someone@example.com",
        "user:password@host without a scheme",
    ],
)
def test_text_without_a_url_password_is_untouched(text: str) -> None:
    assert redact_secrets_in_text(text) == text


def test_a_token_used_as_a_password_keeps_its_own_rule_name() -> None:
    token = "ghp_" + "a1" * 18
    assert redact_secrets_in_text(f"https://x-access-token:{token}@git.example/r") == (
        "https://x-access-token:[REDACTED:github-token]@git.example/r"
    )


def test_structures_and_the_other_callers_keep_the_user_and_host() -> None:
    url = f"postgres://nova:{_PW}@db/nova"
    clean = f"postgres://nova:{_MARK}@db/nova"
    assert redact_json_strings({"env": [url]}) == {"env": [clean]}
    assert redact_text(url) == clean
    assert gate_comment_body(url, redact=True) == (clean, True)


@pytest.mark.parametrize("strategy", ["mask", "hash", "drop"])
def test_capsule_scan_redacts_and_the_proof_holds_no_password_digest(
    tmp_path: Path, strategy: str
) -> None:
    line = json.dumps({"dsn": f"postgres://nova:{_PW}@db/nova"}) + "\n"
    (tmp_path / "tool-calls.jsonl").write_text(line)
    scanner = SecretScannerV0(tmp_path, "r-1", strategy_overrides={"url-password": strategy})
    proof = scanner.scan_and_redact()

    after = (tmp_path / "tool-calls.jsonl").read_text()
    assert _PW not in after and "postgres://nova:" in after and "@db/nova" in after
    json.loads(after)
    found = [f for f in proof["findings"] if f["rule_id"] == "url-password"]
    assert len(found) == 1 and found[0]["byte_length"] == len(_PW)
    plain = hashlib.sha256(_PW.encode()).hexdigest()
    assert plain not in json.dumps(proof) and plain[:8] not in after
    assert re.fullmatch(r"sha256:[0-9a-f]{64}", found[0]["match_hash"])


def test_a_scanned_capsule_has_no_residual_match(tmp_path: Path) -> None:
    (tmp_path / "outputs").mkdir()
    (tmp_path / "outputs" / "stdout.txt").write_text(f"db=postgres://nova:{_PW}@db/nova\n")
    scanner = SecretScannerV0(tmp_path, "r-1")
    proof = scanner.scan_and_redact()
    rescanned = scanner.residual_scan(proof)
    assert rescanned["findings_count"]["total"] == proof["findings_count"]["total"] == 1
    after = (tmp_path / "outputs" / "stdout.txt").read_text()
    assert after == f"db=postgres://nova:{_MARK}@db/nova\n"
    scanner.assert_manifest_clean({"command": [after]})


@pytest.mark.parametrize(
    "text",
    [
        "a." * 300_000 + "://",
        "x://" * 100_000,
        "x://u:" * 50_000,
        "x://" + "a:" * 300_000,
        "x://u:" + "@" * 300_000 + " ",
        "x://u:" + "p" * 600_000,
        "x://u:" + "\\u00e4" * 100_000,
        "://" * 200_000,
    ],
    ids=["scheme-run", "many-urls", "many-colons", "colon-run", "at-run", "no-at", "escapes",
         "separators"],
)
def test_adversarial_input_is_scanned_in_linear_time(text: str) -> None:
    (pattern,) = [rule["pattern"] for rule in _RULES if rule["id"] == "url-password"]
    started = time.monotonic()
    list(pattern.finditer(text))
    assert time.monotonic() - started < 5.0


def test_a_binary_output_holding_such_a_url_is_dropped(tmp_path: Path) -> None:
    (tmp_path / "outputs").mkdir()
    blob = tmp_path / "outputs" / "state.bin"
    blob.write_bytes(b"\x00\x01" + f"postgres://nova:{_PW}@db/nova".encode() + b"\x00")
    proof = SecretScannerV0(tmp_path, "r-1").scan_and_redact()
    assert not blob.exists()
    assert [f["rule_id"] for f in proof["findings"]] == ["url-password"]


# A URL that is not a web or ssh one (databases since pack 0.12.1, any scheme since 0.13.1):
# an unescaped "/", "?" or "#" in the password is part of it.
@pytest.mark.parametrize(
    ("before", "password", "after"),
    [
        ("postgresql://nova:", f"ab/{_PW}", "@db:5432/nova"),
        ("postgres://nova:", f"/{_PW}+x=", "@db/nova"),
        ("POSTGRESQL+psycopg2://nova:", f"ab/{_PW}", "@db/nova"),
        ("jdbc:postgresql://nova:", f"ab/{_PW}", "@db/nova"),
        ("mysql+mysqlconnector://nova:", f"ab?{_PW}", "@db/nova"),
        ("mariadb+mariadbconnector://nova:", f"ab#{_PW}", "@db/nova"),
        ("postgres://me@srv:", f"a/{_PW}", "@srv.example/nova"),
        ("postgres://:", f"a/{_PW}", "@db"),
        ("postgres://nova:", f"p@ss/{_PW}", "@db/nova"),
        ("postgres://nova:", f"a/b@c/{_PW}", "@db/nova"),
        ("postgres://nova:", f"a,b/c;{_PW}", "@db/nova"),
        ("postgres://nova:", f"12x/{_PW}", "@db/nova"),
        ("postgres://nova:", f"ab/it's{_PW}", "@db/nova?application_name=a@b"),
        ("postgres://nova:", f"ab/{_PW}", "@db/nova,admin@example.com"),
        ('{"dsn": "postgres://nova:', f"ab/{_PW}", '@db/nova"}'),
        ("DSN=\\npostgres://nova:", f"ab/pässwörd{_PW}", "@db/nova\\n"),
        ("redis://:", f"ab/{_PW}", "@cache:6379/0"),
        ("rediss://nova:", f"ab#{_PW}", "@cache:6379/0"),
        ("mongodb+srv://nova:", f"ab?{_PW}", "@cluster.example/db"),
        ("amqps://nova:", f"/{_PW}", "@mq/vhost"),
        ("nats://nova:", f"ab/{_PW}", "@mq:4222,nats://b:4222"),
        ("mssql+pyodbc://nova:", f"ab/{_PW}", "@db/nova?driver=x"),
        ('{"broker": "amqp://nova:', f"ab/{_PW}", '@mq/vhost", "mail": "a@b.example"}'),
    ],
)
def test_a_database_password_with_a_delimiter_is_redacted_whole(
    before: str, password: str, after: str
) -> None:
    expected = f"{before}{_MARK}{after}"
    assert redact_secrets_in_text(before + password + after) == expected
    assert redact_secrets_in_text(expected) == expected
    assert "url-password" not in scan_text_rule_ids(expected)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (f"postgres://u:{_PW}@h/db?application_name=a@b.example",
         f"postgres://u:{_MARK}@h/db?application_name=a@b.example"),
        (f"postgres://u:{_PW}@h?user=a@b.example", f"postgres://u:{_MARK}@h?user=a@b.example"),
        (f"postgres://u:{_PW}@h/db,owner@b.example", f"postgres://u:{_MARK}@h/db,owner@b.example"),
        (f"postgres://u:5432@h/db {_PW}@x", f"postgres://u:{_MARK}@h/db {_PW}@x"),
        (f"postgres://u:{_PW}@h/db|postgres://v:{_PW}@i/db",
         f"postgres://u:{_MARK}@h/db|postgres://v:{_MARK}@i/db"),
        (f"postgres://u:a/{_PW}@h/db;postgres://v:{_PW},x@i",
         f"postgres://u:{_MARK}@h/db;postgres://v:{_MARK}@i"),
    ],
)
def test_a_database_url_keeps_what_follows_its_password(text: str, expected: str) -> None:
    assert redact_secrets_in_text(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "postgresql://localhost:5432/nova",
        "postgresql://db:5432/nova?user=admin@corp.example",
        "postgresql://db:5432?user=admin@corp.example",
        "postgres://db:5432/nova@archive",
        "mysql://db:3306/nova#a@b",
        "postgres://h1:5432,h2:5432/nova?user=a@b",
        "postgres://h1,h2:5432/nova@x",
        "postgres://[::1]:5432/nova?user=a@b",
        "postgres://[fe80::1]/nova@x",
        "postgres://db/nova?options=k:v@x",
        "postgres:///nova?host=/var/run/pg&user=a@b",
        "postgres://db:5432/nova then write to a@b.example",
        "postgres://db:5432/nova,owner@b.example",
        "postgres://db:${PORT}/nova?user=a@b",
        "postgres://db:$PORT/nova?sslmode=require&user=a@b",
        "url = 'postgres://app:' + pw + '@db/nova'",
        '{"url":"postgres://db:5432/nova","mail":"a@b.example"}',
        json.dumps({"c": "connect postgres://db:5432/nova\n@retry(3)"}),
        "<postgres://db:5432/nova><a@b.example>",
        "https://gw.example:8443/a/b@c",
        "redis://cache:6379/0?client=a@b",
        "git+https://github.com:443/org/repo@v1.0",
        "http://localhost:x/users/a@b.example",
        "WSS://gw.example:port/feed?user=a@b",
        "mongodb://h1:27017,h2:27017/db?authSource=a@b",
        "amqp://mq:5672/vhost@x",
        "docker://registry.example:5000/org/app@sha256:0f",
        "s3://bucket/key:v1/a@b",
        "nats://mq:4222 then write to a@b.example",
        '{"url":"redis://cache:6379/0","mail":"a@b.example"}',
        "git+ssh://git@git.example:org/repo.git@v1",
        "'postgres://db:{port}/nova'.split('@')",
        "['postgres://db:{port}/nova','a@b.example']",
    ],
)
def test_an_ordinary_url_or_code_sample_is_untouched(text: str) -> None:
    assert redact_secrets_in_text(text) == text


# A password that starts like a port, and (since pack 0.13.2) one in a web URL. What follows
# the "@" tells them from a path: a host with a port or a path, or for a web URL a host name.
@pytest.mark.parametrize(
    ("before", "password", "after"),
    [
        ("redis://:", f"12345/{_PW}", "@h"),  # no user, so nothing the digits could be a port of
        ("redis://:", f"1/{_PW}", "@cache:6379/0"),
        ("redis://:", f"12345,{_PW}", "@h"),
        ("postgres://nova:", f"123/{_PW}", "@db/nova"),
        ("postgres://nova:", f"1?{_PW}", "@db:5432"),
        ("postgres://nova:", f"12#{_PW}", "@db/nova?sslmode=require"),
        ("postgres://nova:", f"12345,{_PW}", "@db/nova"),
        ("postgres://nova:", f"123/p@ss/{_PW}", "@db/nova"),
        ("postgres://nova:", f"123/{_PW}", "@db?sslmode=require"),
        ("mongodb://nova:", f"99/{_PW}", "@h1:27017,h2:27017/db"),
        ("mongodb://nova:", f"99/{_PW}", "@h1,h2/db"),
        ("postgres://nova:", f"123/{_PW}", "@[fe80::1]:5432/nova"),
        ("amqp://nova:", "123/" + "wordsonly", "@mq:5672/vh"),
        ("redis://nova:", f"12345/{_PW}", "@cache"),  # a digit before a letter: no path name
        ("redis://nova:", "12345/" + "a+Bc=", "@cache"),
        ("redis://nova:", "99999/" + "wordsonly", "@cache"),  # not a port
        ("redis://nova:", "01234/" + "wordsonly", "@cache"),
        ('{"dsn": "redis://:', f"12345/{_PW}", '@h", "mail": "a@b.example"}'),
        ("https://alice:", f"ab/{_PW}", "@git.example/org/repo.git"),
        ("https://alice:", f"ab/{_PW}", "@git.example"),
        ("https://alice:", f"ab/{_PW}", "@gateway:8443/v1"),
        ("https://alice:", f"ab/{_PW}", "@gateway/v1"),
        ("https://alice:", f"ab/{_PW}", "@gateway"),
        ("https://alice:", f"/{_PW}", "@git.example/r"),
        ("https://alice:", f"ab?{_PW}", "@git.example/r"),
        ("https://alice:", f"ab#{_PW}", "@git.example/r"),
        ("https://alice:", f"12x/{_PW}", "@git.example/r"),
        ("https://alice:", f"99999/{_PW}", "@git.example/r"),
        ("https://alice:", "ab/" + "wordsonly", "@git.example/r"),
        ("https://:", f"ab/{_PW}", "@git.example/r"),
        ("git+https://me@corp.example:", f"ab/{_PW}", "@git.example/r"),
        ("WSS://alice:", f"ab/{_PW}", "@feed.example/live"),
        ("s3n://" + "AKIA:", "ab/cD3" + "fGh+/" + _PW, "@bucket/key"),
        ("grpc://nova:", "words" + "only", "@svc:50051"),
        ("grpc://nova:", "words/" + "only", "@svc:50051"),
        ("postgres://nova:", f"ab/{_PW}", "@v2"),  # a host may be named like a version
        ("postgres://nova:", f"ab/{_PW}", "@v2.db.example"),
        ("s3://nova:", f"ab/{_PW}", "@v2.store.example"),
        ("https://alice:", f"ab/{_PW}", "@v2.gw.example/r"),
        # Starts like the placeholder of a port, but is none.
        ("https://alice:", "$ecret/" + _PW, "@git.example/r"),
        ("https://alice:", "port12ab/" + _PW, "@git.example/r"),
        ("https://alice:", "$(ab/" + _PW, "@git.example/r"),
        ("https://alice:", "%(ab)/" + _PW, "@git.example/r"),
        ("https://alice:", "{{ab/" + _PW, "@git.example/r"),
        ("redis://nova:", "$ECRET/" + _PW, "@cache/0"),
        ("redis://nova:", "PORT/" + _PW, "@cache/0"),
        ("redis://nova:", "{ab}/" + _PW, "@cache/0"),
        ("redis://:", "$PORT/" + _PW, "@cache/0"),  # no user, so no host before the colon
        # Before the "@" directly, nothing is a port.
        ("https://alice:", "$PORT", "@git.example/r"),
        ("https://alice:", "{{port}}", "@git.example/r"),
        ("https://alice:", "PORT1", "@git.example/r"),
    ],
)
def test_a_password_that_reads_like_a_port_or_a_path_is_redacted_whole(
    before: str, password: str, after: str
) -> None:
    expected = f"{before}{_MARK}{after}"
    assert redact_secrets_in_text(before + password + after) == expected
    assert redact_secrets_in_text(expected) == expected
    assert "url-password" not in scan_text_rule_ids(expected)


@pytest.mark.parametrize(
    "text",
    [
        "s3://bucket:x/a@b",
        "s3://bucket:x/a@b/c",
        "gs://bucket:logs/daily/a@b",
        "docker://registry:latest/img@v1",
        "docker://registry:v1.2/img2@v1.2.3",
        "docker://registry.example:5000/org/app@v1",
        "docker://localhost:5000/llama3.1@latest",
        "docker://registry:latest/img2@sha256:" + "0f" * 32,
        "oci://registry:stable/charts/nova@v0.9",
        "grpc://svc:name/method@v2",
        "grpc://svc:name/pkg.Service/GetUser@v2",
        "grpc://svc:50051/pkg.Service@v2/method",
        "docker://registry:latest/img2@v1.2.3-rc1",
        "redis://cache:6379/0@x",
        "npm://registry:4873/pkg@v1.2.3/dist",
        "postgres://db:65535/nova@archive",
        "https://gw.example:8443/v1/users/alice@corp.example/messages",
        "https://registry.example:4873/@scope/pkg",
        "https://registry.example:4873/@scope/pkg2a/x",
        "http://:8080/users/a@b.example/x",
        "https://host:port/@scope/pkg",
        "https://host:PORT/users/a@b.example/x",
        "http://svc:http/users/a@b.example/x",
        "http://localhost:${PORT}/users/a@b.example/x",
        "http://localhost:{port}/users/a@b.example/x",
        "http://localhost:$PORT/users/a@b.example/x",
        "http://localhost:%d/users/a@b.example/x",
        "http://localhost:xxxx/users/a@b.example/x",
        "http://localhost:{{port}}/@me/x",
        "http://localhost:{{ports.web}}/users/a@b.example/x",
        "http://localhost:${{PORT}}/users/a@b.example/x",
        "http://localhost:%(port)s/@me/x",
        "http://localhost:%(port)d?mail=a@b.example/x",
        "http://localhost:$(PORT)/users/a@b.example/x",
        "http://localhost:$HTTP_PORT2/users/a@b.example/x",
        "http://localhost:$port/users/a@b.example/x",
        "http://localhost:PORT1/users/a@b.example/x",
        "http://localhost:web_port_1/users/a@b.example/x",
        "amqp://mq:$PORT/vhost@prod/",
        "amqp://mq:${MQ_PORT:-5672}/vhost@prod/",
        "amqp://mq:{port}/vhost@prod/",
        "kafka://b1:{{ports.port1}}/topic@group/",
        "redis://cache:%(port)s/0/a@b.example/x",
        "mongodb://h1:$(PORT1),h2:$(PORT2)/db@x/",
        "https://github.com:org/repo@v1.0",
        "https://github.com:org/repo@main",
        "https://unpkg.example/@scope/pkg@1.2.3/x",
        "https://gw.example/v1:generate/a@b.example/x",
        "https://alice:tag?mail=a@b.example/x",
    ],
)
def test_a_reference_that_holds_an_at_sign_stays_readable(text: str) -> None:
    assert redact_secrets_in_text(text) == text


@pytest.mark.parametrize(
    "text",
    [
        "http://api:v1/users/a@b.example/x",
        "http://localhost:8080a/x@y.example/",
        "amqp://mq:5672/vhost@prod/",
        "redis://cache:6379/12ab/joe@corp.example/x",
    ],
)
def test_a_url_that_could_hold_a_password_is_masked_although_it_holds_none(text: str) -> None:
    # The documented price of masking when in doubt (docs/architecture/run-capsule.md).
    assert "url-password" in scan_text_rule_ids(text)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (f"https://alice:{_PW}@git.example/users/bob@corp.example/x",
         f"https://alice:{_MARK}@git.example/users/bob@corp.example/x"),
        (f"https://a:ab/{_PW}@h/r and https://b:ab/{_PW}@h/s",
         f"https://a:{_MARK}@h/r and https://b:{_MARK}@h/s"),
    ],
)
def test_a_web_url_keeps_what_follows_its_password(text: str, expected: str) -> None:
    assert redact_secrets_in_text(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "postgres://u:" * 50_000,
        "postgres://u:a/" * 40_000,
        "postgres://u:a@" * 40_000,
        "postgres://u:" + "a/" * 300_000,
        "postgres://u:" + "@" * 300_000,
        "postgres://u:x" + "@" * 300_000 + " ",
        "postgres://u:x" + "@a" * 200_000,
        "postgres://u:x/" + "@a" * 200_000,
        "postgres://u:x" + "/@" * 200_000 + " ",
        "postgres://u:" + "?a" * 300_000,
        "postgres://u:x/?" + "a" * 600_000,
        "postgres://u:" + ":/" * 300_000,
        "postgres://u:x/" + "\\u00e4" * 100_000,
        "mariadb+" + "a" * 600_000 + "://u:x/y",
        "redis://u:" * 60_000,
        "redis://u:a/" * 50_000,
        "redis://u:" + "a/" * 300_000,
        "redis://u:" + "a?b#" * 150_000,
        "redis://u:x/" + "p" * 600_000,
        "nats://u:a/b," * 40_000,
        "redis://u:1/" * 50_000,
        "redis://u:1/" + "a" * 600_000,
        "redis://u:1/" + "@a" * 300_000,
        "redis://u:1/" + "@a.b," * 100_000,
        "redis://u:1/" + "@a," * 200_000 + "/",
        "redis://u:1/" + "@v1/" * 150_000,
        "redis://u:1/" + "\\u00e4" * 100_000,
        "https://u:a/" * 50_000,
        "https://u:" + "a/" * 300_000,
        "https://u:a/" + "@a" * 300_000,
        "https://u:a/" + "@a.b/" * 120_000 + " ",
        "https://u:a/x" + "@" * 600_000,
        "https://u:" + "${A" * 200_000,
        "https://u:" + "{{a" * 200_000,
        "https://u:$(" + "a" * 600_000,
        "https://u:" + "port" * 150_000 + "/a@b/",
        "redis://u:" + "${port" * 100_000 + "/a@b/",
        "redis://u:${port:" * 40_000,
        "https://" + "a@" * 300_000 + ":a/b@c/d",
        "s3://u:" + "a/" * 300_000,
        "s3://" + "a:" * 300_000 + "/x@b",
        "x://u:a@v1" * 60_000,
        "x://u:/" + "a@v1." * 100_000,
    ],
    ids=["many-urls", "many-slashed", "many-at", "slash-run", "at-run", "x-at-run", "segments",
         "tail-segments", "slash-at", "queries", "long-name", "colon-slash", "escapes", "driver",
         "other-urls", "other-slashed", "other-slash-run", "other-mixed-run", "other-no-at",
         "url-list", "port-urls", "port-no-at", "port-at-run", "port-hosts", "port-host-list",
         "port-versions", "port-escapes", "web-urls", "web-slash-run", "web-at-run",
         "web-hosts", "web-only-at", "web-placeholders", "web-templates", "web-open-template",
         "web-port-words", "other-templates", "other-open-templates", "web-user-run", "ref-slash-run",
         "ref-colons", "versions", "version-run"],
)
def test_a_hostile_database_url_is_scanned_in_linear_time(text: str) -> None:
    (pattern,) = [rule["pattern"] for rule in _RULES if rule["id"] == "url-password"]
    started = time.monotonic()
    list(pattern.finditer(text))
    assert time.monotonic() - started < 5.0
