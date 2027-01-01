"""A setting that reads as if a protection were on must not be ignored without a word."""

from __future__ import annotations

import logging
import re
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli import _server_preflight as pf
from novafabric.cli.main import app
from novafabric.server import _protections as prot
from novafabric.server import api_keys, factory
from novafabric.server.config import ServerConfigFileError, load_config

runner = CliRunner()
SRC = Path(prot.__file__).resolve().parents[1]
SECRET = "VALUE-NEVER-" + "ECHOED-4410"
OVERLAP = "NOVA_API_KEY_ROTATE_OVERLAP_S"


def _write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "server.yaml"
    path.write_text(text)
    return path


#: What reads as on, and the setting the message must name.
REFUSED = [
    ("tls: {cert_path: /a, key_path: /b}", {}, "tls.enabled"),
    ("tls: {cert_path: /a, key_path: null}", {}, "tls.enabled"),
    ("", {"NOVA_TLS_CERT_PATH": "/a", "NOVA_TLS_KEY_PATH": "/b"}, "NOVA_TLS_ENABLED"),
    ("step_up: {max_age_seconds: 60}", {}, "step_up.enabled"),
    ("", {"NOVAFABRIC_SERVER_STEP_UP_MAX_AGE_SECONDS": "60"}, "step_up.enabled"),
    ("", {"NOVAFABRIC_SERVER_STEPUP_ENABLED": "1"}, "NOVAFABRIC_SERVER_STEP_UP_ENABLED"),
    ("", {"NOVAFABRIC_SERVER_TLS_ENABLED": "1"}, "NOVA_TLS_ENABLED"),
    ("", {"NOVA_TLS_ENABLE": "1"}, "NOVA_TLS_ENABLED"),
    ("", {"NOVAFABRIC_SERVER_API_KEYS_ENFORCE": "1"}, "API_KEYS_ENFORCE_WORKSPACE_BINDING"),
]


@pytest.mark.parametrize(("text", "env", "named"), REFUSED)
def test_start_refuses_a_protection_that_is_not_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, text: str, env: dict[str, str], named: str
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    path = _write(tmp_path, text)

    result = runner.invoke(app, ["server", "start", "--config", str(path)])

    assert result.exit_code == 2, result.output
    assert "Refusing to start" in result.output and named in result.output
    assert len(result.output.strip().splitlines()) == 1
    assert not home.exists()  # no token file, no database
    with pytest.raises(prot.UnprotectedStartError):  # a --workers process agrees
        factory.resolve_config(path)
    doctor, _ = pf.check_config(path)
    assert doctor.status == "FAIL" and named in doctor.detail


@pytest.mark.parametrize(
    ("text", "env"),
    [
        ("", {}),
        ("tls: {enabled: false, cert_path: /a}\nstep_up: {enabled: false, max_age_seconds: 9}", {}),
        ("step_up: {max_age_seconds: 60}", {"NOVAFABRIC_SERVER_STEP_UP_ENABLED": "1"}),
        ("rate_limits: {enabled: false, quota: {max_bytes_hard: 5}}", {}),
        # A null asks for nothing, as a template with empty values writes it.
        ("tls: {cert_path: null, key_path: null}", {}),
        ("tls:\n  cert_path:\n  key_path:\n", {}),
    ],
)
def test_a_stated_choice_is_accepted_quietly(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    text: str,
    env: dict[str, str],
) -> None:
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    with caplog.at_level(logging.WARNING):
        factory.resolve_config(_write(tmp_path, text))
    assert [r for r in caplog.records if r.name == prot.logger.name] == []


@pytest.mark.parametrize("proto", ["tcp", "udp", "sctp"])
@pytest.mark.parametrize(
    "service",
    [
        "NOVAFABRIC_SERVER",
        "NOVA_TLS",
        "NOVA_TLS_ENABLED",
        "NOVAFABRIC_SERVER_TLS",
        "NOVAFABRIC_SERVER_STEP_UP",
        "NOVAFABRIC_SERVER_API_KEYS",
        "NOVAFABRIC_SERVER_WEBHOOKS",
    ],
)
def test_the_variables_of_a_kubernetes_service_are_not_settings(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    service: str,
    proto: str,
) -> None:
    """Kubernetes sets these in every pod of the namespace, from the Service's name."""
    link = f"{service}_PORT_443_{proto.upper()}"
    for name, value in {
        f"{service}_SERVICE_HOST": "10.0.0.1",
        f"{service}_SERVICE_PORT": "443",
        f"{service}_SERVICE_PORT_HTTPS": "443",
        f"{service}_PORT": f"{proto}://10.0.0.1:443",
        link: f"{proto}://10.0.0.1:443",
        f"{link}_PROTO": proto,
        f"{link}_PORT": "443",
        f"{link}_ADDR": "10.0.0.1",
    }.items():
        monkeypatch.setenv(name, value)
    with caplog.at_level(logging.WARNING):
        config = factory.resolve_config(_write(tmp_path, "port: 8123"))
    assert config.port == 8123
    assert [r for r in caplog.records if r.name == prot.logger.name] == []


def test_a_port_variable_that_is_not_a_service_address_is_still_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVA_TLS_PORT", "8443")
    with pytest.raises(prot.UnprotectedStartError, match="NOVA_TLS_PORT"):
        factory.resolve_config(_write(tmp_path, ""))
    monkeypatch.delenv("NOVA_TLS_PORT")
    monkeypatch.setenv("NOVAFABRIC_SERVER_PORT", "http")
    with pytest.raises(ValueError, match="http"):
        factory.resolve_config(_write(tmp_path, ""))


@pytest.mark.parametrize(
    ("text", "env", "named"),
    [
        ("rate_limits: {quota: {max_bytes_hard: 5}}", {}, "rate_limits.quota"),
        ("", {"NOVAFABRIC_SERVER_RATE_LIMITS_INGEST_RATE": "5"}, "rate_limits.enabled"),
        ("", {"NOVAFABRIC_SERVER_RATELIMIT_ENABLED": SECRET}, "RATE_LIMITS_ENABLED"),
        ("", {OVERLAP: "5m"}, OVERLAP),
        ("", {OVERLAP: "99999999999999"}, OVERLAP),
        ("", {OVERLAP: "9" * 5000}, OVERLAP),
    ],
)
def test_a_limit_that_is_not_on_is_said(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    text: str,
    env: dict[str, str],
    named: str,
) -> None:
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    path = _write(tmp_path, text)
    config = load_config(path, strict=True)
    prot.check_protections(config)  # starts

    [warning] = prot.protection_warnings(config)
    assert named in warning and SECRET not in warning
    doctor, _ = pf.check_config(path)
    assert doctor.status == "WARN" and named in doctor.detail


def test_a_second_security_block_is_refused(tmp_path: Path) -> None:
    path = _write(tmp_path, "step_up: {enabled: true}\nport: 8081\nstep_up: {}\n")
    with pytest.raises(ServerConfigFileError, match="more than once.*step_up"):
        load_config(path, strict=True)
    doctor, _ = pf.check_config(path)
    assert doctor.status == "FAIL" and "step_up" in doctor.detail


def test_another_repeated_key_is_said(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    path = _write(
        tmp_path, f"oidc: {{audience: {SECRET}}}\ningest:\n  zip_max_entries: 5\n  zip_max_entries: 0\n"
    )
    with caplog.at_level(logging.WARNING):
        load_config(path, strict=True)
    assert "ingest.zip_max_entries" in caplog.text and SECRET not in caplog.text
    doctor, _ = pf.check_config(path)
    assert doctor.status == "WARN" and "ingest.zip_max_entries" in doctor.detail


def test_the_same_key_in_two_blocks_is_not_a_repeat(tmp_path: Path) -> None:
    text = "tls: {enabled: false}\nstep_up: {enabled: true}\n"
    assert load_config(_write(tmp_path, text), strict=True).step_up.enabled is True


def test_a_secret_file_others_can_read_is_said(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    offline, kek = tmp_path / "offline.pem", tmp_path / "kek.bin"
    for path in (offline, kek):
        path.write_text(SECRET)
        path.chmod(0o644)
    monkeypatch.setenv("NOVAFABRIC_OFFLINE_KEY_PATH", str(offline))
    monkeypatch.setenv("NOVAFABRIC_WEBHOOKS_KEK_PATH", str(kek))
    config = load_config(_write(tmp_path, ""), strict=True)

    lines = prot.protection_warnings(config)
    assert len(lines) == 2 and SECRET not in "".join(lines)
    assert str(offline) in lines[0] and str(kek) in lines[1]
    assert str(kek) in pf.check_secret_files(config).detail

    offline.chmod(0o600)
    kek.chmod(0o600)
    assert prot.protection_warnings(config) == []
    assert pf.check_secret_files(config).status == "PASS"
    kek.unlink()
    assert pf.check_secret_files(config).status == "FAIL"


@pytest.mark.parametrize("raw", ["5m", "-1", "1.5", "nan", "99999999999999", "9" * 5000])
def test_rotation_refuses_an_unusable_window(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, raw: str
) -> None:
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    db = tmp_path / "registry.db"
    _, record = api_keys.create_key(owner="o", roles=["reader"], actor="t", db_path=db)
    monkeypatch.setenv(OVERLAP, raw)
    args = ["server", "api-key", "rotate", record["key_id"], "--db-path", str(db)]

    result = runner.invoke(app, args)
    assert result.exit_code == 2, result.output
    registry, error = result.output.strip().splitlines()
    assert registry.startswith("Registry: ") and OVERLAP in error
    assert len(api_keys.list_keys(db_path=db)) == 1  # no successor

    monkeypatch.setenv(OVERLAP, " 300 ")
    result = runner.invoke(app, args)
    assert result.exit_code == 0 and "window of 300s" in result.output


def test_the_longest_window_is_a_date_and_one_second_more_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    db = tmp_path / "registry.db"
    _, record = api_keys.create_key(owner="o", roles=["reader"], actor="t", db_path=db)
    most = api_keys.MAX_ROTATE_OVERLAP_S
    args = ["server", "api-key", "rotate", record["key_id"], "--db-path", str(db)]

    result = runner.invoke(app, [*args, "--overlap-seconds", str(most + 1)])
    assert result.exit_code == 2, result.output
    assert str(most) in result.output and "No key was rotated" in result.output
    assert len(api_keys.list_keys(db_path=db)) == 1

    result = runner.invoke(app, [*args, "--overlap-seconds", str(most)])
    assert result.exit_code == 0, result.output
    assert len(api_keys.list_keys(db_path=db)) == 2


def test_the_known_variables_are_the_ones_the_source_reads() -> None:
    pattern = re.compile(r"[\"'](NOVAFABRIC_SERVER_[A-Z_]*[A-Z]|NOVA_TLS_[A-Z_]*[A-Z])[\"']")
    read = {
        name
        for path in SRC.rglob("*.py")
        if path.name != "_protections.py"
        for name in pattern.findall(path.read_text(encoding="utf-8"))
    }
    built = {  # assembled from parts in server/config.py
        name
        for name in prot.KNOWN_ENV
        if re.search(r"_RATE_LIMITS_(INGEST|READ|ADMIN)_", name)
        or re.search(r"_CAPSULE_STORE_(BACKEND|BUCKET|PREFIX|ENDPOINT_URL)$", name)
    }
    assert len(built) == 10
    assert read | built == prot.KNOWN_ENV


# -- keys that name a workspace while the binding is off ----------------------


def _bound_key_warnings(db: Path, **config: object) -> list[str]:
    from novafabric.server.config import ServerConfig

    found = prot.protection_warnings(ServerConfig(db_path=str(db), **config), {}, files=False)
    return [line for line in found if "name a workspace" in line]


def test_a_workspace_bound_key_is_named_while_enforcement_is_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    db = tmp_path / "registry.db"
    assert _bound_key_warnings(db) == []
    assert not db.exists()

    api_keys.create_key("unbound", ["reader"], actor="test", db_path=db)
    assert _bound_key_warnings(db) == []

    _, record = api_keys.create_key(
        "ci", ["admin"], actor="test", workspace="ml", db_path=db
    )
    (warning,) = _bound_key_warnings(db)
    assert warning.startswith("1 API key(s)")
    assert "enforce_workspace_binding" in warning
    assert _bound_key_warnings(db, api_keys={"enforce_workspace_binding": True}) == []

    api_keys.revoke_key(record["key_id"], actor="test", db_path=db)
    assert _bound_key_warnings(db) == []


def test_a_database_path_that_cannot_be_looked_at_counts_no_keys(tmp_path: Path) -> None:
    from novafabric.server._protections import _bound_keys

    assert _bound_keys(str(tmp_path / ("a" * 400))) == 0
