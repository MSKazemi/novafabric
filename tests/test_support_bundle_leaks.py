"""What a support bundle must not carry: unlisted config fields, some password and
webhook forms, environment values in an error text, and a file others can read."""

from __future__ import annotations

import json
import os
import random
import stat
import tarfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml

from novafabric.support_bundle import REDACTION_RULESET_VERSION, _redact, build_support_bundle
from novafabric.support_bundle._config import project_config
from novafabric.support_bundle._redact import (
    mask_record_text,
    redact_line,
    redact_value,
    without_unseen,
)
from novafabric.support_bundle._scrub import LocalIdentity, scrub_text

_PW = "Fake-Pw-1234"
_MAIL = "alice.smith@corp.example"
_GROUP = "hr-case-4411-bob-jones"
_HOOK_SECRET = "0123456789abcdef" * 2
# Built from pieces so that no scanner reads this file as a real webhook.
_HOOK_PATH = f"aaaa@bbbb/IncomingWebhook/{_HOOK_SECRET}/cccc"
_TEAMS = "https://contoso.webhook." + f"office.com/webhookb2/{_HOOK_PATH}"
_OUTLOOK = "https://outlook." + f"office.com/webhook/{_HOOK_PATH}"


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in list(os.environ):
        if name.startswith(("NOVAFABRIC_", "NOVA_")):
            monkeypatch.delenv(name)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "nova-home"))


def _members(bundle: Path) -> dict[str, str]:
    contents: dict[str, str] = {}
    with tarfile.open(bundle, "r:gz") as tar:
        for member in tar.getmembers():
            extracted = tar.extractfile(member)
            assert extracted is not None
            contents[member.name] = extracted.read().decode()
    return contents


def _bundle(tmp_path: Path, config: dict[str, Any] | None = None) -> dict[str, str]:
    path = tmp_path / "server.yaml"
    if config is not None:
        path.write_text(yaml.safe_dump(config))
    out = tmp_path / "bundle.tar.gz"
    build_support_bundle(out, config_path=path)
    return _members(out)


def _config_member(tmp_path: Path, config: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    text = _bundle(tmp_path, config)["config.redacted.yaml"]
    return text, yaml.safe_load(text)


# ---------- config: allow-listed fields only ----------


def test_the_config_member_carries_no_address_or_group_name(tmp_path: Path) -> None:
    text, shown = _config_member(tmp_path, {
        "saml": {
            "enabled": True,
            "attribute_role_map": {
                "attribute": "mail",
                "mapping": {_MAIL: ["admin"], "bob@corp.example": ["reader"]},
                "default_roles": ["reader"],
            },
        },
        "scim": {"enabled": True, "group_role_map": {_GROUP: "admin"}},
        "rate_limits": {"quota": {"max_bytes_hard": 5, "orgs": {"acme-bank": {}}}},
    })

    for needle in (_MAIL, "bob@corp.example", _GROUP, "acme-bank"):
        assert needle not in text
    assert shown["saml"]["attribute_role_map"] == {
        "attribute": "mail", "mapping": "[2 entries]", "default_roles": ["reader"],
    }
    assert shown["scim"] == {"enabled": True, "group_role_map": "[1 entries]"}
    assert shown["rate_limits"]["quota"] == {"max_bytes_hard": 5, "orgs": "[1 entries]"}


def test_keys_the_server_does_not_read_are_counted_and_not_copied(tmp_path: Path) -> None:
    text, shown = _config_member(tmp_path, {
        "port": 7433,
        "smtp_pass": _PW,
        "basic_auth": f"admin:{_PW}",
        "teams_url": _TEAMS,
        "contacts": [_MAIL],
        _MAIL: ["admin"],
        "saml": {"enabled": False, "note": _PW},
    })

    for needle in (_PW, _MAIL, _HOOK_SECRET, "teams_url", "contacts", "note"):
        assert needle not in text
    assert shown == {"port": 7433, "saml": {"enabled": False}, "unknown_keys_omitted": 6}


def test_listed_fields_keep_only_what_their_type_allows(tmp_path: Path) -> None:
    text, shown = _config_member(tmp_path, {
        "host": "0.0.0.0",
        "port": _PW,
        "backend": _PW,
        "insecure_no_auth": _PW,
        "db_path": f"/srv/{_MAIL}/registry.db",
        "oidc": {
            "issuer_url": f"https://bob:{_PW}@idp.corp.example:8443/realms/{_GROUP}?x={_PW}",
            "audience": _GROUP,
        },
        "capsule_store": {"backend": "s3", "bucket": "acme-bank", "endpoint_url": "nonsense"},
        "scim_token": _PW,
        "tls": _PW,
    })

    for needle in (_PW, _MAIL, _GROUP, "acme-bank"):
        assert needle not in text
    assert shown["host"] == "0.0.0.0"
    assert shown["port"] == shown["backend"] == shown["insecure_no_auth"] == "[SET]"
    assert shown["db_path"] == "[SET]"
    assert shown["oidc"] == {
        "issuer_url": "https://idp.corp.example:8443/[OMITTED]", "audience": "[SET]",
    }
    assert shown["capsule_store"] == {"backend": "s3", "bucket": "[SET]", "endpoint_url": "[SET]"}
    assert shown["scim_token"] == "[REDACTED]"
    assert shown["tls"] == "[SET]"


def test_every_server_config_field_has_a_rule() -> None:
    """A new server setting stays out of the bundle's text until someone classifies it."""
    from pydantic import BaseModel

    from novafabric.server.config import ServerConfig, _model_in
    from novafabric.server.saml import ALLOWED_SAML_ROLES
    from novafabric.support_bundle._config import _ROLES, CONFIG_FIELDS

    def check(model: type[BaseModel], rules: dict[str, Any], where: str) -> None:
        assert set(rules) == set(model.model_fields), f"{where or 'server config'} fields"
        for name, info in model.model_fields.items():
            shape = _model_in(info.annotation)
            if shape is not None and shape[0] == "model":
                check(shape[1], rules[name], f"{where}{name}.")
            else:
                assert not isinstance(rules[name], dict), f"{where}{name} is not a block"

    check(ServerConfig, CONFIG_FIELDS, "")
    assert _ROLES == ALLOWED_SAML_ROLES


# ---------- password and webhook forms ----------


@pytest.mark.parametrize("line", [
    f"INFO smtp_pass={_PW}",
    f"smtp_pass: {_PW}",
    f"DB_PASS={_PW}",
    f"export PGPASS={_PW}",
    f"smtpPass={_PW}",
    f"basic_auth=admin:{_PW}",
    f"basic_auth: admin:{_PW}",
    f'{{"basicAuth": "admin:{_PW}"}}',
    f"auth=admin:{_PW}",
    f"pass={_PW}",
    f'{{"user": "a", "pass": "{_PW}"}}',
    f"password_salt={_PW}",
    f"salt: {_PW}",
])
def test_a_password_under_these_names_is_masked(line: str) -> None:
    assert _PW not in redact_line(line)


@pytest.mark.parametrize("key", [
    "smtp_pass", "DB_PASS", "basic_auth", "salt", "password_salt", "basicAuth",
])
def test_a_value_under_these_keys_is_masked(key: str) -> None:
    assert redact_value({key: _PW}) == {key: "[REDACTED]"}


@pytest.mark.parametrize("url", [_TEAMS, _OUTLOOK])
def test_a_teams_webhook_loses_its_path(url: str) -> None:
    shown = redact_line(f"post {url} failed")

    assert _HOOK_SECRET not in shown
    assert "office.com/webhook" in shown and shown.endswith(" failed")


@pytest.mark.parametrize("line", [
    "tests passed=3 failed=0",
    "bypass=true",
    "compass: north",
    "insecure_no_auth=True",
    "auth_method: oidc",
    "salt_rounds=10",
    "basalt: rock",
    "PASS: test_login",
    "auth: ok",
    "pass_rate=0.5",
])
def test_names_that_only_look_alike_are_kept(line: str) -> None:
    assert redact_line(line) == line


@pytest.mark.parametrize("unit", [
    "a_pass", "_pass", "dbpass ", "salt.", ".salt", "auth ", "basic_auth.", 'pass"', "pass =",
    "webhook.office.com/webhookb2",
])
def test_long_runs_of_the_new_forms_take_linear_time(unit: str) -> None:
    """Quadratic time would need hours here; the suite's timeout is the limit."""
    redact_line(unit * 100_000)


# ---------- a user and password after a bare "auth:" ----------


@pytest.mark.parametrize("line", [
    f"auth: admin:{_PW}",
    f"INFO smtp auth: admin:{_PW} rejected",
    f"Auth : {_MAIL}:{_PW}",
    f'auth: "admin:{_PW}"',
    f"auth: 'admin:two words {_PW}'",
    f"auth: admin:ab,cd;{_PW}",
    f'{{"msg": "bad login\\nauth: admin:{_PW}"}}',
])
def test_an_auth_pair_loses_its_password(line: str) -> None:
    for shown in (redact_line(line), mask_record_text(line)):
        assert _PW not in shown
        assert "uth" in shown and "[REDACTED]" in shown


def test_an_auth_pair_keeps_the_user_and_the_rest_of_the_line() -> None:
    line = f"INFO auth: admin:{_PW} rejected"

    assert redact_line(line) == "INFO auth: admin:[REDACTED] rejected"


_PAIR_HEAD, _PAIR_TAIL = "Zq7head", "Zq7tail"


@pytest.mark.parametrize("line", [
    f'auth: admin:{_PAIR_HEAD}"{_PAIR_TAIL}',
    f"auth: admin:{_PAIR_HEAD}'{_PAIR_TAIL}",
    f'auth: "admin:{_PAIR_HEAD}\\"{_PAIR_TAIL}"',
    f"auth: 'admin:{_PAIR_HEAD}'{_PAIR_TAIL}'",
    f'auth: admin:"{_PAIR_HEAD} {_PAIR_TAIL}"',
    f'auth: \\"admin:{_PAIR_HEAD} {_PAIR_TAIL}\\"',
    f'auth: \\"admin:{_PAIR_HEAD}\\\\\\"{_PAIR_TAIL}\\" done',
    f'auth: \\"admin\\":\\"{_PAIR_HEAD} {_PAIR_TAIL}\\"',
    f'auth: "admin":"{_PAIR_HEAD} {_PAIR_TAIL}"',
    f"auth: 'admin': '{_PAIR_HEAD} {_PAIR_TAIL}'",
    f'auth: "admin":{_PAIR_TAIL}',
    f"auth: DOMAIN\\admin:{_PAIR_TAIL}",
    f"auth: realm/admin:{_PAIR_TAIL}",
    f"auth: o'brien:{_PAIR_TAIL}",
    f"auth: basic admin:{_PAIR_TAIL}",
    f"auth: Basic Administrator:{_PAIR_TAIL}",
    f"auth: a:{_PAIR_HEAD},auth: b:{_PAIR_TAIL}",
    f"auth: a:{_PAIR_HEAD};auth: b:{_PAIR_TAIL}",
    f"auth: jane@corp.example:{_PAIR_TAIL}",
    "auth: jane@corp.example:73519",
    "auth: admin:73519",
    "auth: error:Zq7tail",
    "auth: sha256:Zq7tail",
    # A second ``auth:`` inside what the first one reads.
    f"auth: auth: admin:{_PAIR_TAIL}",
    f"auth: failed,auth: admin:{_PAIR_TAIL}",
    f"auth:auth:admin:{_PAIR_TAIL}",
    f"password: auth: admin:{_PAIR_TAIL}",
    # A URL in the value.
    f"""auth: a:https://u:{_PAIR_HEAD}",'{_PAIR_TAIL}@host""",
    f"""auth: a:x,https://u:{_PAIR_HEAD}",'{_PAIR_TAIL}@host""",
    f"""auth: a:'x,https://u:{_PAIR_HEAD}',{_PAIR_TAIL}@host""",
    # More than the shape that is kept.
    f"auth: john.doe:2024){_PAIR_TAIL}",
    f"auth: db.local:5432;{_PAIR_TAIL}",
    f"auth: error:401){_PAIR_TAIL}",
    f'auth: "Basic admin:{_PAIR_TAIL}"',
    f"auth: admin :{_PAIR_TAIL}",
    f"auth: admin[1]:{_PAIR_TAIL}",
])
def test_no_part_of_an_auth_pair_password_is_left(line: str) -> None:
    for shown in (redact_line(line), mask_record_text(line)):
        for part in (_PAIR_HEAD, _PAIR_TAIL, "73519"):
            assert part not in shown


@pytest.mark.parametrize("line, shown", [
    (f'{{"m": "auth: admin:{_PW}", "n": 1}}', '{"m": "auth: admin:[REDACTED]", "n": 1}'),
    (f'{{"m":"auth: admin:{_PW}","n":1}}', '{"m":"auth: admin:[REDACTED]","n":1}'),
    (f'{{"m":"auth: \\"admin:{_PW}\\"","n":1}}',
     '{"m":"auth: \\"admin:[REDACTED]\\"","n":1}'),
    (f'auth: "admin:{_PW}" refused', 'auth: "admin:[REDACTED]" refused'),
    (f"""{{"m":"auth: 'a:{_PW}'","n":1}}""", """{"m":"auth: 'a:[REDACTED]'","n":1}"""),
    (f"""{{'m': 'auth: "a:{_PW}"', 'n': 1}}""", """{'m': 'auth: "a:[REDACTED]"', 'n': 1}"""),
])
def test_the_text_around_an_auth_pair_stays(line: str, shown: str) -> None:
    assert redact_line(line) == shown


@pytest.mark.parametrize("line", [
    "auth: sha256:" + "0f" * 32,
    "auth: arn:aws:iam::123456789012:role/reader",
    "auth: did:web:example.org",
    "auth: error:401",
    "auth: error:ECONNREFUSED",
    "auth: code:invalid_grant",
    "auth: localhost:5432",
    "auth: db.local:5432",
    "auth: 10.0.0.7:443",
    "auth: 10:32:01",
    "auth: 2026-12-26T10:32:01Z",
    "auth: client.go:42:17: expired",
    '{"m":"auth: db.local:5432","n":1}',
    "auth: a:https://idp.example.org/login",
])
def test_a_known_shape_after_auth_is_kept(line: str) -> None:
    assert redact_line(line) == line
    assert mask_record_text(line) == line


@pytest.mark.parametrize("line", [
    "auth: ok",
    "auth: failed",
    "auth: error: connection refused",
    "auth: user admin: login rejected",
    "auth: https://idp.example.org/login",
    "auth: std::io::Error",
    "auth: client.go:42: expired",
    "auth: db.local:5432",
    "auth:  status: 401",
    "oauth: admin:visible",
    "auth_method: basic:visible",
    "author: jane:visible",
])
def test_ordinary_auth_text_without_a_pair_is_kept(line: str) -> None:
    assert redact_line(line) == line


@pytest.mark.parametrize("unit", [
    "auth: ", "auth:a", "auth:a:", "auth: 'a:", "auth:a.", "auth: a.b:1", " ",
    'auth:a:"', "auth:a:'x", 'auth:a:\\"', "auth:\\", 'auth:a:x"}', 'auth:a:"x ', "auth: basic ",
    "auth:arn:aws:", 'auth: "arn:aws', "auth:did:a:", "auth:a:x://@", "auth:a[", "auth :",
])
def test_long_runs_of_auth_pairs_take_linear_time(unit: str) -> None:
    line = "auth: " + unit * (200_000 // len(unit))
    started = time.perf_counter()
    redact_line(line)
    assert time.perf_counter() - started < 10.0


# ---------- the auth pair rule never shows what the other rules hide ----------


# Built from pieces so that no scanner reads this file as a real key.
_FAKE_KEY = "gh" + "p_" + "Ab1" * 5 + "A"
_PIECES = (
    "auth", "auth: ", "a:", ":", " ", "x", ",", ";", '"', "'", "\\", "@", "https://", "[1]", "}",
    "Bearer ", "Basic ", "--password ", "--pwd ", "--token ", "password=", "token: ",
    "Authorization: ", "did:", "error:", "-", _FAKE_KEY, "sk" + "-",
    "\u200b", "\u00ad", "\ufeff", "\x00", "\x07",
)


def _lines() -> list[str]:
    rng = random.Random(1109)
    built = [
        "auth: a:" + "".join(rng.choice(_PIECES) for _ in range(rng.randint(1, 7))) + "Zq7cred99"
        for _ in range(2000)
    ]
    built += [
        "".join(rng.choice(_PIECES) for _ in range(rng.randint(2, 12))) + " Zq7cred99"
        for _ in range(2000)
    ]
    for unseen in ("", "\u200b", "\u00ad", "\ufeff", "\x00", "\x07"):
        for word in ("Bearer", "--password", "--pwd", "--token"):
            built.append(f"auth: a:x{unseen}{word} Zq7cred99")
    built.append(f"auth: a:{_FAKE_KEY}--pwd Zq7cred99")
    return built


def _only_hides_more(shown: str, without_the_rule: str) -> bool:
    """Whether *shown* is *without_the_rule* with only further stretches replaced."""
    text, rest = without_unseen(without_the_rule), without_unseen(shown).split("[REDACTED]")
    if len(rest) == 1:
        return rest[0] == text
    first, *middle, last = rest
    if not text.startswith(first):
        return False
    at = len(first)
    for piece in middle:
        found = text.find(piece, at)
        if found < 0:
            return False
        at = found + len(piece)
    return text.endswith(last) and len(text) - len(last) >= at


@pytest.mark.parametrize("mask", [redact_line, mask_record_text])
def test_the_auth_pair_rule_shows_nothing_the_other_rules_hide(
    monkeypatch: pytest.MonkeyPatch, mask: Callable[[str], str]
) -> None:
    lines = _lines()
    shown = [mask(line) for line in lines]
    monkeypatch.setattr(_redact, "_auth_pair_spans", lambda text: [])

    worse = [
        (line, before, after)
        for line, after, before in zip(lines, shown, map(mask, lines))
        if not _only_hides_more(after, before)
    ]

    assert not worse, f"{len(worse)} lines show more, such as {worse[:3]!r}"


@pytest.mark.parametrize("line", [
    "auth: a:x\u200bBearer Zq7cred99",
    "auth: a:x\u00adBearer Zq7cred99",
    "auth: a:x\ufeff--password Zq7cred99",
    "auth: a:x\x00Bearer Zq7cred99",
    "auth: a:x\x07--password Zq7cred99",
])
def test_a_keyword_glued_to_an_auth_pair_keeps_its_value_hidden(line: str) -> None:
    for mask in (redact_line, mask_record_text):
        assert "Zq7cred99" not in mask(line)


def test_a_flag_glued_to_an_auth_pair_stays_hidden_in_a_record() -> None:
    """Only the record form reads a flag that is glued to the word before it."""
    assert "Zq7cred99" not in mask_record_text(f"auth: a:{_FAKE_KEY}--pwd Zq7cred99")


def test_the_ruleset_version_moved() -> None:
    assert REDACTION_RULESET_VERSION == "v27"


def test_the_forms_are_masked_in_a_log_member(tmp_path: Path) -> None:
    logs = tmp_path / "nova-home" / "logs"
    logs.mkdir(parents=True)
    (logs / "app.log").write_text(f"smtp_pass={_PW}\nDB_PASS={_PW}\npost {_TEAMS}\n")

    text = _bundle(tmp_path)["logs/app.log"]

    assert _PW not in text and _HOOK_SECRET not in text


# ---------- doctor.json and health.json ----------


@pytest.mark.parametrize("value", [_PW, "zq9"])
def test_an_unknown_backend_value_is_not_echoed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setenv("NOVAFABRIC_BACKEND", value)

    storage = json.loads(_bundle(tmp_path)["doctor.json"])["storage"]

    assert storage["ok"] is False
    assert value not in storage["error"]
    assert "NOVAFABRIC_BACKEND" in storage["error"]


def test_an_environment_value_in_a_storage_error_is_masked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVA_SITE_LABEL", _PW)

    def refuse() -> None:
        raise ValueError(f"cannot open the store of {_PW!r}")

    monkeypatch.setattr("novafabric.storage.get_backend", refuse)

    storage = json.loads(_bundle(tmp_path)["doctor.json"])["storage"]

    assert storage["error"] == "cannot open the store of '[REDACTED]'"


# ---------- the archive itself ----------


@pytest.mark.parametrize("existing", [False, True], ids=["new", "over-a-readable-file"])
def test_only_the_owner_can_read_the_archive(tmp_path: Path, existing: bool) -> None:
    out = tmp_path / "bundle.tar.gz"
    if existing:
        out.write_bytes(b"old" * 100_000)
        out.chmod(0o644)
    previous = os.umask(0o022)
    try:
        build_support_bundle(out)
    finally:
        os.umask(previous)

    assert stat.S_IMODE(out.stat().st_mode) == 0o600
    assert _members(out)  # nothing of the old content is left behind it
    assert out.stat().st_size < 100_000


# ---------- URLs written with escaped slashes ----------

_BEARER_TAIL = "Zm9vYmFyZmFrZXRva2Vu"


def _escaped(text: str, backslashes: int = 1) -> str:
    """*text* with every slash written as JSON and PHP write it."""
    return text.replace("/", "\\" * backslashes + "/")


@pytest.mark.parametrize("backslashes", [1, 3])
@pytest.mark.parametrize("plain", [
    f"redis://cache:{_PW}@cache:6379/0",
    f'{{"url": "https://bob:{_PW}@host.example/x"}}',
    f"dsn postgresql://nova:{_PW}@db/nova failed",
    f"https://{_PW.replace('-', '')}0123456789abcdef@host.example/repo",
    f"post {_TEAMS} failed",
    "post https://hooks.slack." + f"com/services/T000/B000/{_HOOK_SECRET} failed",
    f"retry with Bearer abcdefgh12/{_BEARER_TAIL}",
])
def test_a_secret_in_a_url_with_escaped_slashes_is_masked(plain: str, backslashes: int) -> None:
    line = _escaped(plain, backslashes)

    for shown in (redact_line(line), mask_record_text(line), redact_value({"v": line})["v"]):
        for needle in (_PW, _PW.replace("-", ""), _HOOK_SECRET, _BEARER_TAIL):
            assert needle not in shown, shown


@pytest.mark.parametrize("line", [
    _escaped('{"url": "https://host.example:443/x"}'),
    _escaped("read a/b and C:/x"),
])
def test_escaped_slashes_without_a_secret_are_kept(line: str) -> None:
    assert redact_line(line) == line


def test_a_secret_found_both_ways_stays_masked_both_ways() -> None:
    line = _escaped(f"password={_PW} redis://u:hunter2x9@cache/0")

    shown = redact_line(line)

    assert _PW not in shown and "hunter2x9" not in shown


@pytest.mark.parametrize("unit", ["\\/", ":\\/\\/a:", 'http:\\/\\/a:"', "\\\\\\\\\\"])
def test_long_runs_of_escaped_slashes_take_linear_time(unit: str) -> None:
    redact_line(unit * 100_000 + "\\/")


def test_an_escaped_url_password_does_not_reach_a_log_member(tmp_path: Path) -> None:
    logs = tmp_path / "nova-home" / "logs"
    logs.mkdir(parents=True)
    (logs / "app.log").write_text(_escaped(f"connect redis://u:{_PW}@cache/0\n"))

    assert _PW not in _bundle(tmp_path)["logs/app.log"]


# ---------- a host name keeps no case (ruleset v26, scrub v2) ----------

_LAPTOP = "Johns-MacBook-Pro"


def test_a_mixed_case_host_name_in_a_config_url_is_scrubbed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("socket.gethostname", lambda: _LAPTOP)
    monkeypatch.setattr("platform.node", lambda: _LAPTOP)

    text, shown = _config_member(tmp_path, {
        "oidc": {"issuer_url": f"http://{_LAPTOP}:4318"},
    })

    assert shown["oidc"]["issuer_url"] == "http://[HOSTNAME]:4318"
    assert _LAPTOP.lower() not in text.lower()


@pytest.mark.parametrize("spelling", [_LAPTOP, _LAPTOP.lower(), _LAPTOP.upper()])
def test_every_case_of_this_hosts_name_is_scrubbed(spelling: str) -> None:
    identity = LocalIdentity(hostnames=(_LAPTOP,))

    assert scrub_text(f"bound on {spelling}:4321", identity) == "bound on [HOSTNAME]:4321"


@pytest.mark.parametrize(("url", "shown"), [
    ("https://IdP.Corp.Example:8443", "https://IdP.Corp.Example:8443"),
    ("https://bob@IdP.Corp.Example/x", "https://IdP.Corp.Example/[OMITTED]"),
    ("http://[FD00::A]:80/", "http://[FD00::A]:80"),
])
def test_a_config_url_keeps_the_host_as_written(url: str, shown: str) -> None:
    assert project_config({"oidc": {"issuer_url": url}})["oidc"]["issuer_url"] == shown


# ---------- a URL whose user info is not where a URL has it ----------

_TOKEN = "S3cretTok3n" + "Value99"


@pytest.mark.parametrize("url", [
    f"https://{_TOKEN}?x@idp.corp",
    f"https://{_TOKEN}#x@idp.corp",
    f"https://{_TOKEN}/x@idp.corp",
    f"https://{_TOKEN}:443/x@idp.corp",
])
def test_a_url_with_an_at_sign_past_the_host_shows_nothing_of_it(url: str) -> None:
    shown = project_config({"oidc": {"issuer_url": url}})

    assert shown == {"oidc": {"issuer_url": "[SET]"}}


# ---------- the v26 names as command-line flags ----------


@pytest.mark.parametrize(("flag", "value"), [
    ("--smtp-pass", "hunter" + "22x"),
    ("--db-pass", "hunter" + "22x"),
    ("--dbpass", "hunter" + "22x"),
    ("--pass", "hunter" + "22x"),
    ("--salt", "9f8e7d" + "6c5b4a"),
    ("--pii-salt", "9f8e7d" + "6c5b4a"),
    ("--basic-auth", "admin:" + "S3cretpw9"),
    ("--proxy_auth", "admin:" + "S3cretpw9"),
])
def test_the_value_after_these_flags_is_masked(flag: str, value: str) -> None:
    for mask in (redact_line, mask_record_text):
        out = mask(f"running: relay {flag} {value} now")
        assert value not in out and flag in out and out.endswith(" now"), out
    assert redact_value({"argv": ["relay", flag, value]}) == {
        "argv": ["relay", flag, "[REDACTED]"]
    }


@pytest.mark.parametrize("line", [
    "run --bypass always now",
    "run --basalt columns now",
    "run --compass north now",
    "run --salt-rounds 120000 now",
    "run --pass-rate 0.9999 now",
    "run --auth-method oidc-code now",
])
def test_flags_that_only_look_alike_keep_their_value(line: str) -> None:
    assert redact_line(line) == line


@pytest.mark.parametrize("unit", [
    "--a-pass ", "--salt", "--_pass", "--basic-auth", "--x-dbpass'", "--" + "a-" * 40,
])
def test_long_runs_of_the_new_flags_take_linear_time(unit: str) -> None:
    redact_line(unit * 50_000)
    mask_record_text(unit * 50_000)


# ---------- a database error that repeats part of the password ----------

_HEAD, _TAIL = "Secr3t", "Pw9x"


@pytest.mark.parametrize(("dsn", "message"), [
    (
        f"postgresql://nova:{_HEAD} {_TAIL}@localhost:1/n",
        f'unexpected spaces found in "{_HEAD} {_TAIL}", use percent-encoded spaces',
    ),
    (
        f"postgresql://nova:{_HEAD}/{_TAIL}@localhost:1/n",
        f'invalid integer value "{_HEAD}" for connection option "port"',
    ),
    (
        f"postgresql://nova:{_HEAD}%zz{_TAIL}@localhost:1/n",
        f'invalid percent-encoded token: "{_HEAD}%zz{_TAIL}"',
    ),
    (
        f"host=localhost password={_HEAD} {_TAIL}",
        f'missing "=" after "{_TAIL}" in connection info string',
    ),
])
def test_a_part_of_the_password_in_a_storage_error_is_masked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, dsn: str, message: str
) -> None:
    monkeypatch.setenv("NOVAFABRIC_POSTGRES_DSN", dsn)

    def refuse() -> None:
        raise ValueError(message)

    monkeypatch.setattr("novafabric.storage.get_backend", refuse)

    error = json.loads(_bundle(tmp_path)["doctor.json"])["storage"]["error"]

    assert _HEAD not in error and _TAIL not in error, error
    assert "[REDACTED]" in error
