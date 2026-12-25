"""Support-bundle handoff review: what a person reads before sharing the archive.

Pins ruleset v5 (HTTP credential carriers, JSON Web Tokens, private-key blocks),
the log collector's refusal to follow a symlink, the per-file size and
placeholder counts in ``MANIFEST.txt``, and a reproducible archive.

Credential-shaped fixtures are assembled at runtime so the source never holds a
contiguous token (push protection scans the public mirror's bytes); the redactor
still receives the exact same strings.
"""

from __future__ import annotations

import hashlib
import json
import os
import socket
import struct
import tarfile
from datetime import datetime, timezone
from pathlib import Path

import pytest

from novafabric.support_bundle import (
    MANIFEST_TEXT_MEMBER,
    build_support_bundle,
    collect_recent_logs,
)
from novafabric.support_bundle._redact import (
    REDACTED,
    redact_line,
    redact_private_key_blocks,
    redact_value,
)

USER = "quintessa"
HOST_FQDN = "box-7f3a9.lab.example"

#: A JSON Web Token, assembled so no contiguous token sits in the source.
JWT = (
    "eyJ" + "hbGciOiJIUzI1NiJ9" + "." + "eyJ" + "zdWIiOiJyZXZpZXcifQ" + "." + "c2lnbmF0dXJlLXZhbHVl"
)
BEARER = "opaque" + "-serve-token-0123456789"
PEM_BODY = ("MIIEow" + "IBAAKCAQEAseededkeybody", "Zm9vYmFy" + "c2VlZGVka2V5Ym9keQ==")


def _pem(kind: str = "RSA PRIVATE KEY") -> str:
    return f"-----BEGIN {kind}-----\n" + "\n".join(PEM_BODY) + f"\n-----END {kind}-----"


@pytest.fixture
def fake_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A made-up HOME with NOVAFABRIC_HOME inside it; real identity never read."""
    home = tmp_path / "home" / USER
    home.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USER", USER)
    monkeypatch.setenv("LOGNAME", USER)
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home / ".novafabric"))
    monkeypatch.delenv("NOVAFABRIC_LOG_DIR", raising=False)
    monkeypatch.delenv("NOVAFABRIC_BACKEND", raising=False)
    monkeypatch.setattr(socket, "gethostname", lambda: HOST_FQDN)
    monkeypatch.setattr("platform.node", lambda: HOST_FQDN)
    return home


def _read(bundle: Path) -> tuple[dict[str, bytes], list[tarfile.TarInfo]]:
    contents: dict[str, bytes] = {}
    with tarfile.open(bundle, "r:gz") as tar:
        infos = tar.getmembers()
        for info in infos:
            handle = tar.extractfile(info)
            assert handle is not None
            contents[info.name] = handle.read()
    return contents, infos


# ---------- ruleset v5: redact_line ----------


@pytest.mark.parametrize(
    "line",
    [
        f"GET /api/runs Authorization: Bearer {BEARER}",
        f'{{"Authorization": "Bearer {BEARER}", "status": 401}}',
        f"proxy-authorization=Basic {BEARER}",
        f"curl -H 'Authorization: Token {BEARER}' http://127.0.0.1:4321/api/runs",
        f"Cookie: theme=dark; nova_session={BEARER}",
        f"Set-Cookie: nova_session={BEARER}; HttpOnly; Path=/",
        f"provider answered 401 for bearer {BEARER}",
        f"decoded {JWT} for run r-1",
    ],
)
def test_http_credentials_and_jwts_are_redacted(line: str) -> None:
    redacted = redact_line(line)
    assert BEARER not in redacted, redacted
    assert JWT not in redacted, redacted
    assert REDACTED in redacted


def test_the_key_driven_rule_no_longer_keeps_the_credential_after_the_scheme() -> None:
    # Before v5 only the first word after "Authorization:" could go; the
    # credential itself is the part that must not survive.
    assert redact_line(f"Authorization: Bearer {BEARER}") == f"Authorization: {REDACTED}"


def test_a_header_value_in_json_stops_at_its_closing_quote() -> None:
    line = f'{{"Authorization": "Bearer {BEARER}", "status": 401}}'
    assert redact_line(line) == f'{{"Authorization": "{REDACTED}", "status": 401}}'


@pytest.mark.parametrize(
    "line",
    [
        "the bearer of bad news",
        "2026-12-02 10:00:00 INFO capsule abc123 validated",
        "entry_hash 9f" + "a" * 62,
        "sha256:" + "b" * 64,
        "run_id 550e8400-e29b-41d4-a716-446655440000",
        "-----BEGIN RSA PRIVATE KEY-----",  # a lone BEGIN line holds no key
    ],
)
def test_v5_rules_leave_ordinary_text_alone(line: str) -> None:
    assert redact_line(line) == line


# ---------- ruleset v5: structured values ----------


def test_http_credential_keys_are_redacted_in_structured_values() -> None:
    value = {
        "bearer": BEARER,
        "headers": {"Authorization": f"Basic {BEARER}", "Cookie": f"s={BEARER}"},
        "tls": {"passphrase": BEARER, "passwd": BEARER},
        "port": 4321,
    }
    redacted = redact_value(value)
    assert BEARER not in json.dumps(redacted)
    assert redacted["port"] == 4321


def test_a_private_key_under_an_ordinary_key_is_redacted() -> None:
    redacted = redact_value({"tls": {"pem": _pem()}})
    pem = redacted["tls"]["pem"]
    for body in PEM_BODY:
        assert body not in pem
    assert pem.startswith("-----BEGIN RSA PRIVATE KEY-----")
    assert pem.endswith("-----END RSA PRIVATE KEY-----")


# ---------- private-key blocks ----------


@pytest.mark.parametrize("kind", ["RSA PRIVATE KEY", "OPENSSH PRIVATE KEY", "PRIVATE KEY"])
def test_private_key_block_body_is_redacted(kind: str) -> None:
    text = f"INFO before\n{_pem(kind)}\nINFO after"
    redacted = redact_private_key_blocks(text)
    for body in PEM_BODY:
        assert body not in redacted
    assert redacted.startswith("INFO before\n")
    assert redacted.endswith("\nINFO after")


def test_a_key_body_without_its_begin_line_is_redacted() -> None:
    # A log tail that starts inside the block.
    text = "\n".join(PEM_BODY) + "\n-----END OPENSSH PRIVATE KEY-----\nINFO after"
    redacted = redact_private_key_blocks(text)
    for body in PEM_BODY:
        assert body not in redacted
    assert redacted.endswith("-----END OPENSSH PRIVATE KEY-----\nINFO after")


def test_an_unterminated_block_is_redacted_to_the_end() -> None:
    redacted = redact_private_key_blocks("-----BEGIN PRIVATE KEY-----\n" + PEM_BODY[0])
    assert PEM_BODY[0] not in redacted


# ---------- log collector ----------


def test_a_private_key_in_a_log_file_is_redacted(tmp_path: Path) -> None:
    (tmp_path / "serve.log").write_text(f"INFO loading key\n{_pem()}\nINFO done\n")
    body = collect_recent_logs(24, log_dir=tmp_path)["logs/serve.log"]
    for secret in PEM_BODY:
        assert secret not in body
    assert "INFO loading key" in body and "INFO done" in body


def test_a_truncated_tail_that_starts_inside_a_key_block_is_redacted(tmp_path: Path) -> None:
    padding = "INFO " + "x" * 200 + "\n"
    log = tmp_path / "big.log"
    log.write_text(padding * 20 + _pem() + "\nINFO tail\n")
    # Budget large enough for the body lines and END, too small for BEGIN.
    budget = len("\n".join(PEM_BODY)) + len("\n-----END RSA PRIVATE KEY-----\nINFO tail\n") + 10
    body = collect_recent_logs(24, max_bytes=budget, log_dir=tmp_path)["logs/big.log"]
    assert body.startswith("[truncated:")
    for secret in PEM_BODY:
        assert secret not in body


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="needs symlinks")
def test_a_symlinked_log_file_is_never_followed(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    secret_file = outside / "credentials"
    secret_file.write_text(f"machine db login nova password-like {BEARER}\n")
    log_dir = tmp_path / "logs"
    log_dir.mkdir()
    (log_dir / "real.log").write_text("INFO real\n")
    (log_dir / "linked.log").symlink_to(secret_file)

    members = collect_recent_logs(24, log_dir=log_dir)
    assert set(members) == {"logs/real.log"}
    assert BEARER not in "".join(members.values())


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="needs symlinks")
def test_only_symlinked_logs_yield_the_honest_readme(tmp_path: Path) -> None:
    target = tmp_path / "target.txt"
    target.write_text("INFO elsewhere\n")
    log_dir = tmp_path / "logs"
    log_dir.mkdir()
    (log_dir / "only.log").symlink_to(target)
    assert set(collect_recent_logs(24, log_dir=log_dir)) == {"logs/README.txt"}


# ---------- MANIFEST.txt: sizes and placeholder counts ----------


def test_manifest_text_gives_each_file_its_size_and_placeholders(
    fake_home: Path, tmp_path: Path
) -> None:
    config = tmp_path / "server.yaml"
    config.write_text(f"api_token: {BEARER}\nhost: 127.0.0.1\nlabel: {HOST_FQDN}\n")
    out = tmp_path / "bundle.tar.gz"
    build_support_bundle(out, config_path=config)
    contents, _ = _read(out)
    text = contents[MANIFEST_TEXT_MEMBER].decode()
    lines = text.splitlines()

    config_size = len(contents["config.redacted.yaml"])
    idx = next(i for i, line in enumerate(lines) if line.startswith("config.redacted.yaml"))
    detail = lines[idx + 1]
    assert f"({config_size} bytes;" in detail
    assert f"1 x {REDACTED}" in detail
    assert "1 x [HOSTNAME]" in detail

    idx = next(i for i, line in enumerate(lines) if line.startswith("env.txt"))
    assert f"({len(contents['env.txt'])} bytes; no placeholders)" in lines[idx + 1]


def test_manifest_text_names_the_redaction_classes(fake_home: Path, tmp_path: Path) -> None:
    out = tmp_path / "bundle.tar.gz"
    build_support_bundle(out)
    text = _read(out)[0][MANIFEST_TEXT_MEMBER].decode()
    assert "redaction ruleset v22" in text
    assert "a token alone in an http(s) URL" in text
    assert "ticket parameters in a URL query" in text
    assert "Authorization or Cookie header" in text
    assert "private-key blocks" in text
    assert "symbolic links" in text


# ---------- reproducible archive ----------


def test_same_inputs_at_the_same_time_give_identical_bytes(fake_home: Path, tmp_path: Path) -> None:
    when = datetime(2026, 12, 2, 10, 0, 0, tzinfo=timezone.utc)
    first = tmp_path / "a" / "first.tar.gz"
    second = tmp_path / "b" / "second-name.tar.gz"
    build_support_bundle(first, created_at=when)
    build_support_bundle(second, created_at=when)
    assert hashlib.sha256(first.read_bytes()).digest() == (
        hashlib.sha256(second.read_bytes()).digest()
    )


def test_archive_entries_and_gzip_header_carry_the_bundle_time_and_no_name(
    fake_home: Path, tmp_path: Path
) -> None:
    when = datetime(2026, 12, 2, 10, 0, 0, tzinfo=timezone.utc)
    out = tmp_path / f"{USER}-bundle.tar.gz"
    build_support_bundle(out, created_at=when)
    raw = out.read_bytes()

    assert raw[:2] == b"\x1f\x8b"
    flags = raw[3]
    assert not flags & 0x08, "gzip header records a file name"
    (gzip_mtime,) = struct.unpack("<I", raw[4:8])
    assert gzip_mtime == int(when.timestamp())
    assert USER.encode() not in raw[:64]

    contents, infos = _read(out)
    assert {info.mtime for info in infos} == {int(when.timestamp())}
    manifest = json.loads(contents["manifest.json"])
    assert manifest["created_at"] == when.isoformat()


def test_an_offset_time_is_recorded_in_utc(fake_home: Path, tmp_path: Path) -> None:
    from datetime import timedelta

    when = datetime(2026, 12, 2, 12, 0, 0, tzinfo=timezone(timedelta(hours=2)))
    out = tmp_path / "bundle.tar.gz"
    build_support_bundle(out, created_at=when)
    manifest = json.loads(_read(out)[0]["manifest.json"])
    assert manifest["created_at"] == "2026-12-02T10:00:00+00:00"


# ---------- review round: prefixed, quoted and tuple-shaped headers ----------

#: base64("user:pass"-shaped), assembled at runtime.
BASIC = "dXNlcjpz" + "M2NyZXRwYXNz"
SESSION = "SESS" + "SECRET123"


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        (f"HTTP_AUTHORIZATION=Basic {BASIC}", f"HTTP_AUTHORIZATION={REDACTED}"),
        (f"HTTP_COOKIE=theme=dark; sessionid={SESSION}", f"HTTP_COOKIE={REDACTED}"),
        (f"X-Authorization: Basic {BASIC}", f"X-Authorization: {REDACTED}"),
        (f"proxy_authorization: Basic {BASIC}", f"proxy_authorization: {REDACTED}"),
        (f'Cookie: a="x"; sessionid={SESSION}', f"Cookie: {REDACTED}"),
        (
            f'Authorization: Digest username="bob", response="{SESSION}"',
            f"Authorization: {REDACTED}",
        ),
        (
            f'{{"headers": "{{\\"Authorization\\": \\"Basic {BASIC}\\"}}"}}',
            f'{{"headers": "{{\\"Authorization\\": \\"{REDACTED}\\"}}"}}',
        ),
        (f"[('authorization', 'Basic {BASIC}')]", f"[('authorization', '{REDACTED}')]"),
        (f"[(b'Cookie', b'sessionid={SESSION}')]", f"[(b'Cookie', b'{REDACTED}')]"),
    ],
)
def test_prefixed_quoted_and_tuple_headers_lose_the_whole_value(line: str, expected: str) -> None:
    assert redact_line(line) == expected


def test_a_quoted_header_value_still_ends_at_its_closing_quote() -> None:
    line = f'"Authorization": "Basic {BASIC}", "status": 401'
    assert redact_line(line) == f'"Authorization": "{REDACTED}", "status": 401'


@pytest.mark.parametrize(
    "line",
    [
        f"retrying with Basic {BASIC} against the proxy",
        f"proxy rejected: basic {BASIC}== (401)",
    ],
)
def test_a_basic_credential_outside_a_header_is_redacted(line: str) -> None:
    assert BASIC not in redact_line(line)


@pytest.mark.parametrize(
    "line",
    [
        'WWW-Authenticate: Basic realm="nova"',
        "basic authentication is disabled",
        "Basic Authentication",
        "stage=authorization outcome=allow run=r-1",
    ],
)
def test_the_basic_rule_leaves_prose_and_challenges_alone(line: str) -> None:
    assert redact_line(line) == line


def test_a_header_pair_in_a_list_has_its_value_redacted() -> None:
    value = {
        "headers": [["Authorization", f"Basic {BASIC}"], ["Cookie", f"sessionid={SESSION}"]],
        "pairs": [("accept", "application/json")],
    }
    redacted = redact_value(value)
    assert redacted["headers"] == [["Authorization", REDACTED], ["Cookie", REDACTED]]
    assert redacted["pairs"] == [["accept", "application/json"]]


# ---------- review round: key bodies the first pass missed ----------


@pytest.mark.parametrize(
    "body",
    [
        # short last line
        f"{PEM_BODY[0]}\n{PEM_BODY[1]}\nAbC=\n-----END PRIVATE KEY-----\nnext line\n",
        # blank line inside
        f"{PEM_BODY[0]}\n\n{PEM_BODY[1]}\n-----END PRIVATE KEY-----\n",
        # RFC 1421 headers of a legacy encrypted key
        "Proc-Type: 4,ENCRYPTED\nDEK-Info: AES-128-CBC,ABCDEF0123456789\n\n"
        f"{PEM_BODY[0]}\n{PEM_BODY[1]}\n-----END RSA PRIVATE KEY-----\n",
    ],
)
def test_an_orphan_key_body_with_short_blank_or_header_lines_is_redacted(body: str) -> None:
    redacted = redact_private_key_blocks(body)
    for secret in PEM_BODY:
        assert secret not in redacted
    assert "AbC=" not in redacted
    assert "DEK-Info" not in redacted


def test_a_pgp_private_key_block_is_redacted() -> None:
    text = (
        "-----BEGIN PGP PRIVATE KEY BLOCK-----\n\n"
        + "\n".join(PEM_BODY)
        + "\n-----END PGP PRIVATE KEY BLOCK-----\n"
    )
    redacted = redact_private_key_blocks(text)
    for secret in PEM_BODY:
        assert secret not in redacted
    assert "-----END PGP PRIVATE KEY BLOCK-----" in redacted


def test_an_orphan_pgp_key_body_is_redacted() -> None:
    text = "\n".join(PEM_BODY) + "\n=AbCd\n-----END PGP PRIVATE KEY BLOCK-----\n"
    redacted = redact_private_key_blocks(text)
    for secret in PEM_BODY:
        assert secret not in redacted


# ---------- residuals: query-string signatures, curl -u, prefixed key bodies ----------

QSIG = "QSIG" + "secretvalue0123"


@pytest.mark.parametrize(
    "line",
    [
        f"GET /b/o?X-Amz-Algorithm=AWS4-HMAC-SHA256&X-Amz-Signature={QSIG} HTTP/1.1",
        f"GET /b/o?X-Amz-Credential={QSIG}%2F20261202%2Fus-east-1 HTTP/1.1",
        f"https://store.example/o?X-Amz-Security-Token={QSIG}&x=1",
        f"https://store.example/o?X-Goog-Signature={QSIG}&X-Goog-Expires=600",
        f"https://acct.blob.example/c/b?sv=2022-11-02&sig={QSIG}&sp=r",
        f"https://api.example/cb;signature={QSIG}",
        f"ws://127.0.0.1:4321/api/events?token={QSIG}&run=r-1",
        f"https://api.example/x?access_token={QSIG}",
    ],
)
def test_query_string_signatures_and_tokens_are_redacted(line: str) -> None:
    redacted = redact_line(line)
    assert QSIG not in redacted
    assert REDACTED in redacted


def test_a_query_signature_keeps_the_parameters_around_it() -> None:
    line = f"https://acct.blob.example/c/b?sv=2022-11-02&sig={QSIG}&sp=r"
    assert redact_line(line) == f"https://acct.blob.example/c/b?sv=2022-11-02&sig={REDACTED}&sp=r"


@pytest.mark.parametrize("line", ["the sig=value in a sentence", "signature=valid run=r-1"])
def test_a_signature_word_outside_a_query_is_left_alone(line: str) -> None:
    assert redact_line(line) == line


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        (f"curl -u admin:{QSIG} https://x", f"curl -u admin:{REDACTED} https://x"),
        (f"curl --user admin:{QSIG} https://x", f"curl --user admin:{REDACTED} https://x"),
        (f"curl --user=admin:{QSIG} https://x", f"curl --user=admin:{REDACTED} https://x"),
        (f"curl --proxy-user 'p:{QSIG}' https://x", f"curl --proxy-user 'p:{REDACTED}' https://x"),
    ],
)
def test_the_password_of_curl_user_is_redacted_and_the_user_kept(line: str, expected: str) -> None:
    assert redact_line(line) == expected


@pytest.mark.parametrize(
    "line", ["curl -u admin https://x", "psql -U nova -h db.internal", "ls -U foo:bar"]
)
def test_a_user_flag_without_a_password_is_left_alone(line: str) -> None:
    assert redact_line(line) == line


def test_an_orphan_key_body_with_a_log_prefix_on_each_line_is_redacted() -> None:
    text = (
        "2026-12-01 INFO key follows\n"
        f"2026-12-01 DEBUG {PEM_BODY[0]}\n"
        f"2026-12-01 DEBUG {PEM_BODY[1]}\n"
        "2026-12-01 DEBUG AbC=\n"
        "2026-12-01 DEBUG -----END PRIVATE KEY-----\n"
        "2026-12-01 INFO after\n"
    )
    redacted = redact_private_key_blocks(text)
    for secret in (*PEM_BODY, "AbC="):
        assert secret not in redacted
    assert "2026-12-01 INFO key follows\n" in redacted  # the prefix and prose stay
    assert redacted.count(f"2026-12-01 DEBUG {REDACTED}") == 3
    assert redacted.endswith("2026-12-01 INFO after\n")


def test_a_prefixed_block_with_its_begin_line_is_redacted() -> None:
    text = (
        "t0 INFO -----BEGIN RSA PRIVATE KEY-----\n"
        f"t1 INFO {PEM_BODY[0]}\n"
        f"t2 INFO {PEM_BODY[1]}\n"
        "t3 INFO -----END RSA PRIVATE KEY-----\n"
        "t4 INFO after\n"
    )
    redacted = redact_private_key_blocks(text)
    for secret in PEM_BODY:
        assert secret not in redacted
    assert redacted.endswith("t4 INFO after\n")


def test_the_prefixed_walk_stops_at_ordinary_log_lines() -> None:
    # A plain word right before the END marker is not a body line, and the walk
    # never reaches the lines above it.
    text = "t0 INFO capsule abc123 validated\nt1 INFO done\nt2 INFO -----END PRIVATE KEY-----\n"
    assert redact_private_key_blocks(text) == text


def test_a_prefixed_key_body_in_a_log_file_is_redacted(tmp_path: Path) -> None:
    (tmp_path / "app.log").write_text(
        f"t1 DEBUG {PEM_BODY[0]}\nt2 DEBUG {PEM_BODY[1]}\nt3 DEBUG -----END PRIVATE KEY-----\n"
    )
    body = collect_recent_logs(24, log_dir=tmp_path)["logs/app.log"]
    for secret in PEM_BODY:
        assert secret not in body


def test_a_long_non_key_text_is_scanned_in_linear_time() -> None:
    """Header-like lines ending in blanks never complete an orphan key body;
    rejecting thousands of them must not take time exponential in their count."""
    import time

    text = "A:" + "\t\nA:" * 20_000
    started = time.perf_counter()
    assert redact_private_key_blocks(text) == text
    assert time.perf_counter() - started < 2.0


def test_an_orphan_body_with_trailing_blanks_on_header_lines_is_still_redacted() -> None:
    text = (
        "Proc-Type: 4,ENCRYPTED \t\nDEK-Info: AES-128-CBC,ABCDEF0123456789\t\n\n"
        f"{PEM_BODY[0]}  \n{PEM_BODY[1]}\n-----END RSA PRIVATE KEY-----\n"
    )
    redacted = redact_private_key_blocks(text)
    assert "DEK-Info" not in redacted
    for secret in PEM_BODY:
        assert secret not in redacted
    assert "-----END RSA PRIVATE KEY-----" in redacted


# ---------- an END line alone, after other text ----------

KEY_LINES = ("MIIEvQ" + "IBADANBgkqhkiG9w0BAQEFAASCBKcwgg" + "SjAgEAAoIBAQ", "AbC" + "d9w==")
END_LINE = "-----END " + "PRIVATE KEY-----"


@pytest.mark.parametrize(
    "lead",
    [
        "bad key:\n",
        "Traceback (most recent call last):\n  File \"x.py\", line 1\nValueError: bad key:\n",
    ],
)
@pytest.mark.parametrize("indent", ["", "    "])
def test_a_key_body_after_other_text_and_before_a_lone_end_line_is_redacted(
    lead: str, indent: str
) -> None:
    body = "".join(f"{indent}{line}\n" for line in (KEY_LINES[0], "", KEY_LINES[0]))
    text = f"{lead}{body}{indent}{KEY_LINES[1]}\n{indent}{END_LINE}\nINFO after"

    redacted = redact_private_key_blocks(text)

    for secret in KEY_LINES:
        assert secret not in redacted
    assert redacted.startswith(lead)
    assert redacted.endswith(f"{indent}{END_LINE}\nINFO after")


def test_a_key_body_that_starts_on_the_line_of_the_message_is_redacted() -> None:
    text = f"bad key: {KEY_LINES[0]}\n{KEY_LINES[1]}\n{END_LINE}"

    redacted = redact_private_key_blocks(text)

    assert redacted == f"bad key: {REDACTED}\n{REDACTED}\n{END_LINE}"


@pytest.mark.parametrize("lead", ["key '", 'key "', "key=", "key:"])
def test_a_key_body_joined_to_its_message_without_a_space_is_redacted(lead: str) -> None:
    text = f"cannot load {lead}{KEY_LINES[0]}\n{END_LINE}"

    redacted = redact_private_key_blocks(text)

    assert redacted == f"cannot load {lead}{REDACTED}\n{END_LINE}"


def test_a_short_lower_case_last_line_does_not_keep_the_body_above_it() -> None:
    text = f"bad key:\n{KEY_LINES[0]}\nabcd\n{END_LINE}"

    redacted = redact_private_key_blocks(text)

    assert redacted == f"bad key:\n{REDACTED}\n{REDACTED}\n{END_LINE}"


@pytest.mark.parametrize(
    "above",
    [
        "INFO reading the key file",
        "done",
        "INFO key stored at /srv/nova/private/keys",
        "INFO capsule abc123 validated\n",
    ],
)
def test_ordinary_log_text_before_a_lone_end_line_is_kept(above: str) -> None:
    text = f"INFO start\n{above}\n{END_LINE}\nINFO after"
    assert redact_private_key_blocks(text) == text
