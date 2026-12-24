"""The opt-in TLS reverse proxy of the single-host Ansible role (#235).

A proxy on the same host makes every remote request arrive over loopback, so the server's
own refusal of anonymous admin on a network bind (ADR-0184, keyed on the bind host) no
longer protects it. These checks pin that the role refuses those settings itself, that the
proxy is off by default, and that it never touches a proxy site it did not write.

The role's ``assert`` and ``when`` expressions and the nginx template are evaluated here
with Jinja; no playbook and no nginx runs. The server the proxy forwards to is the real
``nova server`` app.
"""

from __future__ import annotations

import re
import ssl
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

import jinja2
import pytest
import yaml

from novafabric.server.config import IngestConfig

ROLE = Path(__file__).resolve().parents[2] / "deploy" / "ansible" / "roles" / "novafabric"


def _load(rel: str) -> Any:
    return yaml.safe_load((ROLE / rel).read_text(encoding="utf-8"))


def _walk(tasks: list[dict[str, Any]]) -> Iterator[dict[str, Any]]:
    for task in tasks:
        yield task
        for key in ("block", "rescue", "always"):
            yield from _walk(task.get(key) or [])


def _environment() -> jinja2.Environment:
    env = jinja2.Environment(undefined=jinja2.StrictUndefined, trim_blocks=True)
    env.filters["bool"] = lambda v: str(v).strip().lower() in ("1", "true", "yes", "on")
    env.tests["match"] = lambda value, pattern: re.match(pattern, str(value)) is not None
    return env


def _settings(**overrides: Any) -> dict[str, Any]:
    """A valid proxy configuration, as the role would see it."""
    settings: dict[str, Any] = {
        "novafabric_proxy_server_name": "nova.example.org",
        "novafabric_proxy_listen_address": "0.0.0.0",
        "novafabric_proxy_port": 443,
        "novafabric_proxy_tls_cert_path": "/etc/ssl/nova/fullchain.pem",
        "novafabric_proxy_tls_key_path": "/etc/ssl/nova/privkey.pem",
        "novafabric_proxy_max_body_size": "256m",
        "novafabric_port": 7433,
        "novafabric_service_name": "novafabric",
        "novafabric_server_config": {"host": "127.0.0.1", "port": 7433, "backend": "sqlite"},
    }
    settings.update(overrides)
    return settings


def _refusals(settings: Mapping[str, Any]) -> list[str]:
    """The proxy assert expressions that are false for these settings."""
    (task,) = [t for t in _load("tasks/validate.yml") if "reverse proxy" in t["name"].lower()]
    assert task["when"] == "novafabric_proxy_enabled | bool"
    env = _environment()
    return [
        expression
        for expression in task["ansible.builtin.assert"]["that"]
        if env.compile_expression(expression)(**settings) is not True
    ]


def test_the_proxy_is_off_by_default_and_has_no_default_identity() -> None:
    defaults = _load("defaults/main.yml")
    assert defaults["novafabric_proxy_enabled"] is False
    for name in ("server_name", "tls_cert_path", "tls_key_path"):
        assert defaults[f"novafabric_proxy_{name}"] == "", name
    assert defaults["novafabric_proxy_port"] == 443


def test_an_upload_just_over_the_limit_is_refused_by_the_server_not_nginx() -> None:
    # At the server's own bound nginx would answer first, with an HTML page in place of the
    # server's `payload_too_large` error.
    size = _load("defaults/main.yml")["novafabric_proxy_max_body_size"]
    assert size.endswith("m")
    assert int(size[:-1]) * 1024 * 1024 > IngestConfig().max_upload_bytes


def test_a_valid_proxy_configuration_is_accepted() -> None:
    assert _refusals(_settings()) == []
    assert _refusals(_settings(novafabric_proxy_listen_address="[::]")) == []


def _config(**extra: Any) -> dict[str, Any]:
    return {"host": "127.0.0.1", "port": 7433, "backend": "sqlite", **extra}


@pytest.mark.parametrize(
    "overrides",
    [
        pytest.param({"novafabric_server_config": _config(insecure_no_auth=True)}, id="no-auth"),
        pytest.param(
            {"novafabric_server_config": _config(insecure_no_auth="yes")}, id="no-auth-text"
        ),
        pytest.param(
            {"novafabric_server_config": _config(demo_device_grant=True)}, id="demo-grant"
        ),
        pytest.param(
            {"novafabric_server_config": _config(observability={"metrics_exempt": True})},
            id="open-metrics",
        ),
        pytest.param({"novafabric_server_config": _config(host="0.0.0.0")}, id="public-bind"),
        pytest.param({"novafabric_server_config": _config(port=9000)}, id="other-port"),
        pytest.param(
            {"novafabric_server_config": _config(tls={"enabled": True})}, id="two-tls-ends"
        ),
        pytest.param({"novafabric_proxy_server_name": ""}, id="no-name"),
        pytest.param({"novafabric_proxy_server_name": "a; include /tmp/x"}, id="name-injection"),
        pytest.param({"novafabric_proxy_listen_address": "0.0.0.0;"}, id="bad-address"),
        pytest.param({"novafabric_proxy_port": 7433}, id="port-clash"),
        pytest.param({"novafabric_proxy_port": 0}, id="port-zero"),
        pytest.param({"novafabric_proxy_tls_cert_path": ""}, id="no-cert"),
        pytest.param({"novafabric_proxy_tls_key_path": "key.pem"}, id="relative-key"),
        pytest.param({"novafabric_proxy_max_body_size": "0"}, id="unbounded-body"),
    ],
)
def test_an_unsafe_proxy_configuration_is_refused(overrides: dict[str, Any]) -> None:
    assert _refusals(_settings(**overrides)), overrides


def _render(**overrides: Any) -> str:
    template = (ROLE / "templates" / "nginx.conf.j2").read_text(encoding="utf-8")
    settings = _settings(ansible_managed="managed", novafabric_proxy_hsts_enabled=False)
    settings.update(overrides)
    return _environment().from_string(template).render(**settings)


def test_the_site_terminates_tls_and_forwards_to_loopback() -> None:
    site = _render()
    assert "listen 0.0.0.0:443 ssl;" in site
    assert "ssl_protocols TLSv1.2 TLSv1.3;" in site
    assert "ssl_certificate /etc/ssl/nova/fullchain.pem;" in site
    assert "ssl_certificate_key /etc/ssl/nova/privkey.pem;" in site
    assert "proxy_pass http://127.0.0.1:7433;" in site
    assert "client_max_body_size 256m;" in site
    assert "proxy_buffering off;" in site  # the server streams replay events


def test_the_site_does_not_pass_client_supplied_addresses_or_host_through() -> None:
    site = _render()
    # The server keys rate limits on the forwarded address, so the proxy overwrites it.
    assert "proxy_set_header X-Forwarded-For $remote_addr;" in site
    assert "proxy_add_x_forwarded_for" not in site
    assert "proxy_set_header Host nova.example.org;" in site
    assert "$http_host" not in site
    assert "proxy_set_header Host nova.example.org:8443;" in _render(novafabric_proxy_port=8443)


def test_the_access_log_has_no_query_string_and_no_referer() -> None:
    # nginx's default format logs both, and a client may put `?token=` in either.
    site = _render(novafabric_service_name="novafabric")
    (name, fmt) = re.findall(r"^log_format (\S+)((?:\s+'[^']*')+);", site, re.MULTILINE)[0]
    assert re.findall(r"access_log (\S+) (\S+);", site) == [("/var/log/nginx/access.log", name)]
    logged = set(re.findall(r"\$(\w+)", fmt))
    assert {"remote_addr", "uri", "status"} <= logged
    assert not logged & {
        "request", "request_uri", "args", "query_string", "http_referer", "http_authorization"
    }


def test_two_services_on_one_host_do_not_share_a_log_format_name() -> None:
    # nginx refuses a second log_format of the same name, which would take both sites down.
    names = [
        re.findall(r"^log_format (\S+)", _render(novafabric_service_name=s), re.MULTILINE)
        for s in ("nova-a", "nova-b")
    ]
    assert len(names[0]) == 1 and names[0] != names[1]


def test_the_site_file_name_cannot_collide_with_a_hand_written_one() -> None:
    path = _load("defaults/main.yml")["novafabric_proxy_conf_path"]
    assert path == "/etc/nginx/conf.d/{{ novafabric_service_name }}-ansible.conf"


def test_the_proxy_is_configured_after_the_service_is_ready() -> None:
    main = [t.get("ansible.builtin.import_tasks") for t in _load("tasks/main.yml")]
    assert main.index("service.yml") < main.index("proxy.yml")


def test_a_site_nginx_rejects_is_removed_and_fails_the_play() -> None:
    (block,) = [t for t in _load("tasks/proxy.yml") if "rescue" in t]
    assert block["when"] == "novafabric_proxy_enabled | bool"
    argvs = [t.get("ansible.builtin.command", {}).get("argv") for t in block["block"]]
    assert ["nginx", "-t"] in argvs
    off, fail = block["rescue"]
    assert off["ansible.builtin.import_tasks"] == "proxy_off.yml"
    assert "ansible.builtin.fail" in fail


# --------------------------------------------------------------------------- TLS


def test_the_site_offers_only_modern_tls() -> None:
    site = _render()
    assert re.findall(r"ssl_protocols ([^;]+);", site) == ["TLSv1.2 TLSv1.3"]
    (ciphers,) = re.findall(r"ssl_ciphers ([^;]+);", site)
    names = ciphers.split(":")
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.set_ciphers(ciphers)
    offered = context.get_ciphers()
    # set_ciphers drops an unknown name silently, so each one must come back.
    assert set(names) <= {c["name"] for c in offered}
    for cipher in offered:
        assert cipher["aead"], cipher["name"]
        if cipher["protocol"] != "TLSv1.3":
            assert cipher["name"] in names and cipher["name"].startswith("ECDHE-")


def test_hsts_is_sent_only_when_the_operator_turns_it_on() -> None:
    assert _load("defaults/main.yml")["novafabric_proxy_hsts_enabled"] is False
    assert "Strict-Transport-Security" not in _render()
    site = _render(novafabric_proxy_hsts_enabled=True)
    assert 'add_header Strict-Transport-Security "max-age=31536000" always;' in site
    assert "includeSubDomains" not in site and "preload" not in site


def _key_is_accepted(**stat: Any) -> bool:
    (task,) = [t for t in _load("tasks/proxy.yml") if "private key only root" in t["name"]]
    assert task["when"] == "novafabric_proxy_enabled | bool"
    env = _environment()
    key = {"stat": stat}
    return all(
        env.compile_expression(expression)(novafabric_proxy_key=key) is True
        for expression in task["ansible.builtin.assert"]["that"]
    )


def test_the_private_key_must_be_owned_by_root_and_private() -> None:
    assert _key_is_accepted(exists=True, uid=0, mode="0600")
    assert _key_is_accepted(exists=True, uid=0, mode="0400")
    assert not _key_is_accepted(exists=False)
    assert not _key_is_accepted(exists=True, uid=1000, mode="0600")
    for mode in ("0640", "0644", "0660", "0604", "0700"):
        assert not _key_is_accepted(exists=True, uid=0, mode=mode), mode


def test_the_key_is_checked_before_nginx_is_touched() -> None:
    tasks = _load("tasks/proxy.yml")
    check = next(i for i, t in enumerate(tasks) if "private key only root" in t["name"])
    publish = next(i for i, t in enumerate(tasks) if "rescue" in t)
    assert check < publish
    look = tasks[check - 1]["ansible.builtin.stat"]
    assert look == {"path": "{{ novafabric_proxy_tls_key_path }}", "follow": True}


# --------------------------------------------------------------------------- turning it off


def test_the_role_records_that_it_installed_nginx() -> None:
    (block,) = [t for t in _load("tasks/proxy.yml") if "rescue" in t]
    tasks = block["block"]
    keys = [next(k for k in t if k.startswith("ansible.")) for t in tasks]
    before, install, mark = keys.index("ansible.builtin.stat"), None, None
    install = keys.index("ansible.builtin.package")
    mark = keys.index("ansible.builtin.copy")
    assert before < install < mark
    assert tasks[mark]["ansible.builtin.copy"]["dest"] == "{{ novafabric_proxy_marker_path }}"
    assert tasks[mark]["when"] == "not novafabric_proxy_nginx_before.stat.exists"


def _stops_nginx(site: bool, mark: bool, binary: bool = True) -> bool:
    (task,) = [
        t
        for t in _load("tasks/proxy_off.yml")
        if t.get("ansible.builtin.systemd_service", {}).get("state") == "stopped"
    ]
    assert task["ansible.builtin.systemd_service"]["enabled"] is False
    env = _environment()
    found = {
        "novafabric_proxy_site": {"stat": {"exists": site}},
        "novafabric_proxy_mark": {"stat": {"exists": mark}},
        "novafabric_proxy_binary": {"stat": {"exists": binary}},
    }
    return all(env.compile_expression(e)(**found) is True for e in task["when"])


def test_turning_the_proxy_off_stops_the_nginx_the_role_installed() -> None:
    assert _stops_nginx(site=True, mark=True)
    # An nginx that was there before keeps serving its other sites.
    assert not _stops_nginx(site=True, mark=False)
    # Never enabled, or already off: the operator's use of nginx is left alone.
    assert not _stops_nginx(site=False, mark=True)
    assert not _stops_nginx(site=True, mark=True, binary=False)


def test_nginx_is_stopped_before_the_site_is_removed() -> None:
    # A failed stop leaves the site in place, so the next run tries again.
    tasks = _load("tasks/proxy_off.yml")
    stop = next(i for i, t in enumerate(tasks) if "ansible.builtin.systemd_service" in t)
    remove = next(i for i, t in enumerate(tasks) if "ansible.builtin.file" in t)
    assert stop < remove
    assert tasks[remove]["notify"] == "Reload nginx"


@pytest.mark.parametrize("rel", ["tasks/proxy.yml", "tasks/uninstall.yml"])
def test_off_and_uninstall_share_the_same_steps(rel: str) -> None:
    imports = [t for t in _walk(_load(rel)) if t.get("ansible.builtin.import_tasks")]
    assert "proxy_off.yml" in [t["ansible.builtin.import_tasks"] for t in imports]


def test_the_site_is_the_only_thing_the_proxy_removes() -> None:
    removed = [
        t["ansible.builtin.file"]["path"]
        for rel in ("tasks/proxy.yml", "tasks/proxy_off.yml")
        for t in _walk(_load(rel))
        if t.get("ansible.builtin.file", {}).get("state") == "absent"
    ]
    assert removed == ["{{ novafabric_proxy_conf_path }}"]
    assert len(re.findall(r"^\s*listen ", _render(), re.MULTILINE)) == 1


def test_reloading_never_starts_a_stopped_nginx() -> None:
    facts, reload = [h for h in _load("handlers/main.yml") if h.get("listen") == "Reload nginx"]
    assert "ansible.builtin.service_facts" in facts
    assert reload["ansible.builtin.systemd_service"]["state"] == "reloaded"
    assert "'running'" in reload["when"]


# --------------------------------------------------------------------------- the server


@pytest.mark.parametrize("port", [443, 8443])
def test_nova_server_answers_the_host_the_proxy_sends(
    port: int, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The role runs `nova server start`, which has no Host allow-list (unlike `nova serve`).
    testclient = pytest.importorskip("fastapi.testclient")
    from novafabric.server.app import create_app
    from novafabric.server.config import ServerConfig

    exec_start = (ROLE / "templates" / "novafabric.service.j2").read_text(encoding="utf-8")
    assert "{{ novafabric_nova_bin }} server start " in exec_start
    (host,) = re.findall(r"proxy_set_header Host ([^;]+);", _render(novafabric_proxy_port=port))
    token = "t" * 40
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_CAPSULE_DIR", str(tmp_path / "capsules"))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    monkeypatch.setenv("NOVAFABRIC_SERVER_TOKEN", token)
    app = create_app(ServerConfig(db_path=str(tmp_path / "registry.db")))
    forwarded = {"Host": host, "X-Forwarded-Proto": "https"}
    with testclient.TestClient(app) as client:
        assert client.get("/readyz", headers=forwarded).status_code == 200
        authorized = {**forwarded, "Authorization": f"Bearer {token}"}
        assert client.get("/v0/version", headers=authorized).status_code == 200
        assert client.get("/v0/version", headers=forwarded).status_code == 401
