"""The opt-in TLS reverse proxy of the single-host Ansible role (#235).

A proxy on the same host makes every remote request arrive over loopback, so the server's
own refusal of anonymous admin on a network bind (ADR-0184, keyed on the bind host) no
longer protects it. These checks pin that the role refuses those settings itself, that the
proxy is off by default, and that it never touches a proxy site it did not write.

The role's ``assert`` expressions and the nginx template are evaluated here with Jinja;
no playbook and no nginx runs.
"""

from __future__ import annotations

import re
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


def test_the_default_body_limit_admits_the_largest_capsule_upload() -> None:
    size = _load("defaults/main.yml")["novafabric_proxy_max_body_size"]
    assert size.endswith("m")
    assert int(size[:-1]) * 1024 * 1024 >= IngestConfig().max_upload_bytes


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
    settings = _settings(ansible_managed="managed", **overrides)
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
    remove, fail = block["rescue"]
    assert remove["ansible.builtin.file"] == {
        "path": "{{ novafabric_proxy_conf_path }}",
        "state": "absent",
    }
    assert "ansible.builtin.fail" in fail


@pytest.mark.parametrize("rel", ["tasks/proxy.yml", "tasks/uninstall.yml"])
def test_only_the_roles_own_site_is_removed(rel: str) -> None:
    removed = [
        t["ansible.builtin.file"]["path"]
        for t in _walk(_load(rel))
        if t.get("ansible.builtin.file", {}).get("state") == "absent"
        and "nginx" in str(t.get("name", "")).lower() + str(t["ansible.builtin.file"]["path"])
    ]
    assert removed, rel
    assert set(removed) == {"{{ novafabric_proxy_conf_path }}"}, rel


def test_reloading_never_starts_a_stopped_nginx() -> None:
    facts, reload = [h for h in _load("handlers/main.yml") if h.get("listen") == "Reload nginx"]
    assert "ansible.builtin.service_facts" in facts
    assert reload["ansible.builtin.systemd_service"]["state"] == "reloaded"
    assert "'running'" in reload["when"]
