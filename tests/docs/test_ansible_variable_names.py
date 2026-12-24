"""The Ansible role stops on a ``novafabric_`` variable it does not have.

Ansible ignores a variable nothing reads, so ``novafabric_rate_limit_enabled: true`` left the
rate limits off without a word. ``tasks/check_names.yml`` refuses such a name before the play
changes the host. No Ansible runs here: its expressions and the message template are
evaluated with Jinja, with stand-ins for the three lookups and two filters they use.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import jinja2
import pytest
import yaml

ANSIBLE = Path(__file__).resolve().parents[2] / "deploy" / "ansible"
ROLE = ANSIBLE / "roles" / "novafabric"
NAME = re.compile(r"(?<![\w/.$-])novafabric_[a-z0-9_]*[a-z0-9]\b(?![/.]\w*\.?(?:md|yml|py)\b)")
CHECK = "check_names.yml"


def _load(rel: str) -> Any:
    return yaml.safe_load((ROLE / rel).read_text(encoding="utf-8"))


def _walk(tasks: list[dict[str, Any]] | None) -> Iterator[dict[str, Any]]:
    for task in tasks or []:
        yield task
        for key in ("block", "rescue", "always"):
            yield from _walk(task.get(key))


def _run_check(set_names: list[str]) -> tuple[bool, str]:
    """Whether the check passes with these inventory names set, and its message."""
    (task,) = _load(f"tasks/{CHECK}")
    in_scope = [*set_names, *_load("defaults/main.yml"), *_load("vars/main.yml"), *task["vars"]]

    def lookup(plugin: str, term: str, wantlist: bool = False) -> Any:
        if plugin == "ansible.builtin.file":
            return Path(term).read_text(encoding="utf-8")
        if plugin == "ansible.builtin.varnames":
            assert wantlist
            return [name for name in in_scope if re.search(term, name)]
        assert plugin == "ansible.builtin.template"
        source = (ROLE / "templates" / term).read_text(encoding="utf-8")
        return env.from_string(source).render(scope)

    env = jinja2.Environment(undefined=jinja2.StrictUndefined, trim_blocks=True)
    env.filters["from_yaml"] = yaml.safe_load
    env.filters["difference"] = lambda a, b: [x for x in dict.fromkeys(a) if x not in b]
    scope: dict[str, Any] = {**_load("vars/main.yml"), "role_path": str(ROLE), "lookup": lookup}

    def evaluate(expression: str) -> Any:
        inner = expression.strip().removeprefix("{{").removesuffix("}}")
        return env.compile_expression(inner, undefined_to_none=False)(**scope)

    for name, expression in task["vars"].items():  # written in order of use
        scope[name] = evaluate(expression)
    check = task["ansible.builtin.assert"]
    return all(evaluate(e) for e in check["that"]), evaluate(check["fail_msg"])


@pytest.mark.parametrize(
    ("typo", "meant"),
    [
        ("novafabric_rate_limit_enabled", "novafabric_rate_limits_enabled"),
        ("novafabric_tls_certpath", "novafabric_tls_cert_path"),
        ("novafabric_proxy_hsts_enable", "novafabric_proxy_hsts_enabled"),
        ("novafabric_oidc_isuer_url", "novafabric_oidc_issuer_url"),
        ("novafabric_backup_timer_enbaled", "novafabric_backup_timer_enabled"),
        ("novafabric_backup_before_upgrades", "novafabric_backup_before_upgrade"),
        ("novafabric_sever_token", "novafabric_server_token"),
        ("novafabric_postgres_dns", "novafabric_postgres_dsn"),
        ("novafabric_server_config_extras", "novafabric_server_config_extra"),
    ],
)
def test_a_misspelt_variable_stops_the_play_and_names_the_closest(typo: str, meant: str) -> None:
    ok, message = _run_check(["novafabric_version", typo])
    assert not ok
    assert f"{typo} (did you mean {meant}?)." in message
    assert "\n" not in message.strip()


def test_every_unknown_name_is_reported_and_a_far_one_gets_no_guess() -> None:
    ok, message = _run_check(["novafabric_zzz", "novafabric_portt"])
    assert not ok
    assert "novafabric_portt (did you mean novafabric_port?), novafabric_zzz." in message


def test_enabling_tls_with_a_switch_that_does_not_exist_is_refused() -> None:
    """The role has no such switch: TLS is on when both paths are set."""
    assert not _run_check(["novafabric_tls_enabled"])[0]


def test_every_name_the_role_uses_is_known() -> None:
    """Defaults, derived values, and what tasks register: a second run in one play passes."""
    used = set()
    for path in ROLE.rglob("*"):
        if path.is_file():
            used |= set(NAME.findall(path.read_text(encoding="utf-8")))
    assert len(used) > 80
    assert _run_check(sorted(used))[0], _run_check(sorted(used))[1]


def test_names_in_the_readme_the_example_and_ci_are_known() -> None:
    # A group, two Postgres roles, and the switch the README says does not exist.
    not_variables = {
        "novafabric_servers", "novafabric_app", "novafabric_migrator", "novafabric_tls_enabled",
    }
    for rel in ("README.md", "inventory.example.yml", "site.yml", "restore.yml", "uninstall.yml",
                "ci/idempotence.sh", "ci/proxy_check.py"):
        text = (ANSIBLE / rel).read_text(encoding="utf-8")
        names = set(NAME.findall(text)) - not_variables
        ok, message = _run_check(sorted(names))
        assert ok, f"{rel}: {message}"


def test_the_lists_hold_exactly_what_the_tasks_set() -> None:
    """A leftover entry would let that name through as a misspelt input."""
    made: set[str] = set()
    for path in (ROLE / "tasks").glob("*.yml"):
        for task in _walk(yaml.safe_load(path.read_text(encoding="utf-8"))):
            made |= {task.get("register", ""), *(task.get("vars") or {})}
            made |= set(task.get("ansible.builtin.set_fact") or {})
    derived = _load("vars/main.yml")
    assert set(derived["novafabric_names_set_by_tasks"]) == {
        name for name in made if name.startswith("novafabric_")
    }
    without_default = set(derived["novafabric_names_without_default"])
    assert not without_default & {*_load("defaults/main.yml"), *derived, *made}
    header = (ROLE / "defaults" / "main.yml").read_text(encoding="utf-8").split("# --- Package")[0]
    assert all(name in header for name in without_default)


@pytest.mark.parametrize("entry", ["main.yml", "restore.yml", "uninstall.yml"])
def test_the_names_are_checked_before_anything_else(entry: str) -> None:
    first = _load(f"tasks/{entry}")[0]["ansible.builtin.import_tasks"]
    if first != CHECK:
        assert first == "validate.yml"
        assert _load(f"tasks/{first}")[0]["ansible.builtin.import_tasks"] == CHECK


def test_the_message_never_holds_a_value() -> None:
    template = (ROLE / "templates" / "unknown_names.j2").read_text(encoding="utf-8")
    assert "vars[" not in template and "lookup" not in template
