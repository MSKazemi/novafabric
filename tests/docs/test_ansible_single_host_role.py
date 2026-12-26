"""The single-host Ansible role in ``deploy/ansible/`` keeps its safety properties (#235).

CI lints the role and syntax-checks its playbooks (``.github/workflows/ansible.yml``),
but neither tool knows what the role is for. These checks pin what a reviewer would
otherwise have to re-read on every change:

* secrets and the package version have no defaults, and secrets live in ONE place: the
  0600 root-only ``secrets.env`` that systemd reads. No task carries a secret in its
  arguments, its ``vars`` or its ``environment:`` (with become, Ansible prefixes the
  module command with the environment, which puts it on the sudo command line, in the
  auth log and in ``-vvv`` output). Every ``nova`` command that needs a secret runs in a
  transient systemd unit (``systemd-run``) that reads ``secrets.env`` itself;
* the systemd unit stays hardened and the data directory is its only writable path;
* migrations run on every play, not from a handler, before the service is (re)started,
  on both tracks, MetadataStore first (the order of the Docker image and the Helm chart);
  with Postgres the MetadataStore lives in the same database;
* a new release is installed only after a backup with the installed release (on by
  default) and with the service stopped;
* nothing in the role removes the data or backup directories, and a failed restore
  names the step that failed;
* every ``nova`` command the role runs resolves against the real CLI, flags included,
  so a renamed flag fails here instead of on an operator's host;
* the CI job exists, runs both tools on every playbook, and is pinned to an image;
* Ansible stays external tooling: the role ships no Python plugin (no ``library/``,
  ``module_utils/``, ``*_plugins/`` or ``.py`` file) and no Ansible package enters
  ``pyproject.toml`` or ``uv.lock``. Ansible is GPL-3.0; the role is YAML and Jinja
  that ``ansible-playbook`` reads, which holds only while no Python code in the role
  imports Ansible.
"""

from __future__ import annotations

import base64
import re
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

import pytest
import yaml

from novafabric.cli.introspect import root_command, subcommands

REPO = Path(__file__).resolve().parents[2]
ANSIBLE = REPO / "deploy" / "ansible"
ROLE = ANSIBLE / "roles" / "novafabric"
WORKFLOW = REPO / ".github" / "workflows" / "ansible.yml"

PLAYBOOKS = ("site.yml", "restore.yml", "uninstall.yml")
SECRET_VARS = ("novafabric_postgres_dsn", "novafabric_server_token", "novafabric_scim_token")
SECRET_NAMES = (*SECRET_VARS, "novafabric_secret_env")
SYSTEMD_RUN = "novafabric_systemd_run"
NOVA_BIN = "{{ novafabric_nova_bin }}"

_JINJA_QUOTED = re.compile(r"'([^'{}]+)'")
_FLAG = re.compile(r"(?<![\w/.-])(--?[A-Za-z][\w-]*)")


def _load(path: Path) -> Any:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _task_files() -> list[Path]:
    return sorted((ROLE / "tasks").glob("*.yml")) + [ROLE / "handlers" / "main.yml"]


def _walk_tasks(tasks: list[dict[str, Any]] | None) -> Iterator[dict[str, Any]]:
    for task in tasks or []:
        yield task
        for key in ("block", "rescue", "always"):
            yield from _walk_tasks(task.get(key))


def _all_tasks() -> Iterator[tuple[str, dict[str, Any]]]:
    for path in _task_files():
        for task in _walk_tasks(_load(path)):
            yield path.relative_to(ROLE).as_posix(), task


def _runs_in_systemd(task: Mapping[str, Any]) -> bool:
    module = task.get("ansible.builtin.command")
    return isinstance(module, Mapping) and SYSTEMD_RUN in str(module.get("argv", ""))


def _command_args(task: Mapping[str, Any]) -> list[str] | None:
    """The tokens of a command task that runs ``nova`` (directly or via systemd-run)."""
    module = task.get("ansible.builtin.command")
    if not isinstance(module, Mapping):
        return None
    argv = module.get("argv")
    if _runs_in_systemd(task):
        # systemd-run ... -- <novafabric_nova_argv>: the nova part is a task variable.
        argv = (task.get("vars") or {}).get("novafabric_nova_argv")
    if isinstance(argv, list):
        tokens = [str(t) for t in argv]
        return tokens[1:] if tokens and tokens[0] == NOVA_BIN else None
    if isinstance(argv, str) and "novafabric_nova_bin" in argv:
        # A templated argv list: its literal words are the quoted strings.
        return _JINJA_QUOTED.findall(argv)
    return None


def _exec_start_lines() -> Iterator[tuple[str, str]]:
    for template in sorted((ROLE / "templates").glob("*.service.j2")):
        for line in template.read_text(encoding="utf-8").splitlines():
            if line.startswith("ExecStart="):
                yield template.name, line.removeprefix("ExecStart=")


def _nova_invocations() -> list[tuple[str, list[str], list[str]]]:
    """(where, sub-command words, flags) for every nova command the role runs."""
    found = []
    for where, task in _all_tasks():
        tokens = _command_args(task)
        if tokens is None:
            continue
        words = []
        for token in tokens:
            if token.startswith("-") or "{{" in token:
                break
            words.append(token)
        flags = [t for t in tokens if t.startswith("-")]
        found.append((f"{where}: {task.get('name')}", words, flags))
    for where, line in _exec_start_lines():
        assert line.startswith(NOVA_BIN), f"{where}: ExecStart must run the venv's nova"
        rest = line.removeprefix(NOVA_BIN).split()
        words = []
        for token in rest:
            if token.startswith("-") or "{{" in token:
                break
            words.append(token)
        found.append((f"{where}: ExecStart", words, _FLAG.findall(line)))
    return found


def _resolve(words: list[str]) -> Any:
    command = root_command()
    for word in words:
        children = subcommands(command)
        assert children is not None and word in children, f"nova {' '.join(words)}: no {word!r}"
        command = children[word]
    return command


def _option_names(command: Any) -> set[str]:
    names = {"--help"}
    for param in getattr(command, "params", []):
        names.update(getattr(param, "opts", []))
        names.update(getattr(param, "secondary_opts", []))
    return names


# --------------------------------------------------------------------------- structure


@pytest.mark.parametrize(
    "rel",
    [
        "README.md",
        "ansible.cfg",
        ".ansible-lint",
        "inventory.example.yml",
        *PLAYBOOKS,
        "roles/novafabric/tasks/main.yml",
        "roles/novafabric/tasks/restore.yml",
        "roles/novafabric/tasks/uninstall.yml",
        "roles/novafabric/handlers/main.yml",
        "roles/novafabric/defaults/main.yml",
        "roles/novafabric/meta/main.yml",
        "roles/novafabric/templates/novafabric.service.j2",
        "roles/novafabric/templates/secrets.env.j2",
    ],
)
def test_role_file_exists(rel: str) -> None:
    assert (ANSIBLE / rel).is_file(), f"deploy/ansible/{rel} is missing"


def test_every_playbook_targets_the_role() -> None:
    for name in PLAYBOOKS:
        text = (ANSIBLE / name).read_text(encoding="utf-8")
        assert "hosts: novafabric_servers" in text, name
        assert "novafabric" in text, name


def test_the_hpc_playbook_stays_separate() -> None:
    assert (REPO / "deploy" / "hpc" / "ansible" / "install.yml").is_file()
    assert "deploy/hpc" not in (ROLE / "tasks" / "main.yml").read_text(encoding="utf-8")


# --------------------------------------------------------------------------- secrets


def test_secrets_and_version_have_no_defaults() -> None:
    defaults = _load(ROLE / "defaults" / "main.yml")
    for var in (*SECRET_VARS, "novafabric_version"):
        assert var not in defaults, f"{var} must come from the inventory or vault, never a default"


def test_the_version_is_required_and_pinned_exactly() -> None:
    validate = (ROLE / "tasks" / "validate.yml").read_text(encoding="utf-8")
    assert "novafabric_version is defined" in validate
    variables = _load(ROLE / "vars" / "main.yml")
    assert "'=='" in variables["novafabric_requirement"]


def test_the_secrets_file_is_root_only() -> None:
    config = _load(ROLE / "tasks" / "config.yml")
    by_src = {
        t["ansible.builtin.template"]["src"]: t for t in config if "ansible.builtin.template" in t
    }
    secrets = by_src["secrets.env.j2"]
    assert secrets["ansible.builtin.template"]["mode"] == "0600"
    assert secrets["ansible.builtin.template"]["owner"] == "root"
    assert "no_log" in secrets
    assert by_src["server.yaml.j2"]["ansible.builtin.template"]["mode"] == "0640"


def _playbook_tasks() -> Iterator[tuple[str, dict[str, Any]]]:
    for name in PLAYBOOKS:
        for play in _load(ANSIBLE / name):
            yield name, play
            for key in ("tasks", "pre_tasks", "post_tasks", "handlers"):
                for task in _walk_tasks(play.get(key)):
                    yield name, task


def test_no_task_carries_a_secret_in_its_arguments_or_environment() -> None:
    offenders = []
    for where, task in [*_all_tasks(), *_playbook_tasks()]:
        label = f"{where}: {task.get('name')}"
        env = str(task.get("environment", ""))
        if any(s in env for s in SECRET_NAMES) or re.search(r"dsn|token|password", env, re.I):
            offenders.append(f"{label}: secret in environment ({env})")
        for key, args in task.items():
            if not key.startswith("ansible."):
                continue
            if key == "ansible.builtin.assert":
                continue  # validation reads the secrets; it runs nothing
            if key == "ansible.builtin.template" and args.get("src") == "secrets.env.j2":
                continue  # the one place secrets are written, root-only 0600
            text = f"{args} {task.get('vars', '')}"
            hits = [s for s in SECRET_NAMES if s in text]
            if hits:
                offenders.append(f"{label}: {key} gets {hits}")
    assert not offenders, offenders


def test_only_the_secrets_template_renders_a_secret() -> None:
    for template in sorted((ROLE / "templates").glob("*.j2")):
        if template.name == "secrets.env.j2":
            continue
        text = template.read_text(encoding="utf-8")
        assert not any(s in text for s in SECRET_NAMES), template.name
    runtime_env = str(_load(ROLE / "vars" / "main.yml")["novafabric_runtime_env"])
    assert not any(s in runtime_env for s in SECRET_NAMES), "secret in novafabric.env"
    for where, line in _exec_start_lines():
        assert "dsn" not in line.lower() and "token" not in line.lower(), where


def test_nova_commands_that_need_a_secret_run_in_systemd() -> None:
    needs_secret = {("db", "upgrade"), ("restore",), ("backup", "create")}
    found = []
    for where, task in _all_tasks():
        tokens = _command_args(task)
        if not tokens:
            continue
        key = tuple(tokens[:2]) if tokens[0] in ("db", "backup") else tuple(tokens[:1])
        if key in needs_secret:
            found.append(key)
            assert _runs_in_systemd(task), f"{where}: {task.get('name')} must use systemd-run"
            assert "environment" not in task and "become_user" not in task, where
    assert {("db", "upgrade"), ("restore",), ("backup", "create")} <= set(found)


def test_transient_units_read_secrets_through_systemd_under_the_sandbox() -> None:
    variables = _load(ROLE / "vars" / "main.yml")
    props = variables["novafabric_unit_properties"]
    for prop in (
        "User={{ novafabric_user }}",
        "EnvironmentFile={{ novafabric_env_file }}",
        "EnvironmentFile={{ novafabric_secrets_file }}",
        "NoNewPrivileges=yes",
        "ProtectSystem=strict",
        "ReadWritePaths={{ novafabric_data_dir }}",
        "ProtectHome=yes",
        "PrivateTmp=yes",
    ):
        assert prop in props, prop
    run = variables[SYSTEMD_RUN]
    for flag in ("'systemd-run'", "'--wait'", "'--pipe'", "'--collect'"):
        assert flag in run, flag


# --------------------------------------------------------------------------- systemd unit


def test_the_unit_is_hardened_and_writes_only_the_data_dir() -> None:
    unit = (ROLE / "templates" / "novafabric.service.j2").read_text(encoding="utf-8")
    for directive in (
        "NoNewPrivileges=yes",
        "ProtectSystem=strict",
        "ProtectHome=yes",
        "PrivateTmp=yes",
        "User={{ novafabric_user }}",
    ):
        assert directive in unit, directive
    writable = [line for line in unit.splitlines() if line.startswith("ReadWritePaths=")]
    assert writable == ["ReadWritePaths={{ novafabric_data_dir }}"]
    assert "--insecure-no-auth" not in unit


# --------------------------------------------------------------------------- migrations


def _upgrades(path: Path) -> list[tuple[str, list[str]]]:
    """(task name, nova argv) of every ``nova db upgrade`` in one file, in file order."""
    return [
        (str(task.get("name")), tokens)
        for task in _walk_tasks(_load(path))
        if (tokens := _command_args(task)) and tokens[:2] == ["db", "upgrade"]
    ]


def _track(tokens: list[str]) -> str:
    return tokens[tokens.index("--track") + 1] if "--track" in tokens else "metadata"


@pytest.mark.parametrize("rel", ["tasks/migrate.yml", "tasks/restore.yml"])
def test_both_tracks_migrate_metadata_store_first(rel: str) -> None:
    upgrades = _upgrades(ROLE / rel)
    assert [_track(tokens) for _, tokens in upgrades] == ["metadata", "registry"], upgrades
    for name, tokens in upgrades:
        assert tokens[tokens.index("--backend") + 1] == "{{ novafabric_backend }}", name
        assert "--revision" not in tokens, f"{name}: migrate to the packaged head"


def test_db_upgrade_runs_only_from_migrate_and_restore() -> None:
    where = {
        w
        for w, task in _all_tasks()
        if (tokens := _command_args(task)) and tokens[:2] == ["db", "upgrade"]
    }
    assert where == {"tasks/migrate.yml", "tasks/restore.yml"}, where


def test_migrations_run_on_every_play_before_the_service_starts() -> None:
    # Not handler-only: a handler runs only when notified, so a failed run would lose the
    # migration and the retry would start the new release on the old schema.
    handlers = _load(ROLE / "handlers" / "main.yml")
    assert not any("ansible.builtin.command" in h for h in handlers), "no command handlers"
    for rel in ("tasks/install.yml", "tasks/config.yml", "tasks/service.yml"):
        text = (ROLE / rel).read_text(encoding="utf-8")
        assert "Migrate NovaFabric" not in text, f"{rel}: migrations are not notified"
    for task in _walk_tasks(_load(ROLE / "tasks" / "migrate.yml")):
        if (tokens := _command_args(task)) and tokens[:2] == ["db", "upgrade"]:
            assert "when" not in task, f"{task['name']}: must run on every play"
            assert task.get("changed_when") is not True, f"{task['name']}: at head, no change"
    service = _load(ROLE / "tasks" / "service.yml")
    keys = [next(k for k in task if k.startswith("ansible.")) for task in service]
    migrate = next(
        i
        for i, task in enumerate(service)
        if task.get("ansible.builtin.import_tasks") == "migrate.yml"
    )
    assert "when" not in service[migrate], "the migration import must not be conditional"
    flush = keys.index("ansible.builtin.meta")
    start = next(i for i, t in enumerate(service) if t.get("ansible.builtin.systemd_service"))
    assert migrate < flush < start, "migrate, then restart handlers, then start"
    main = [t.get("ansible.builtin.import_tasks") for t in _load(ROLE / "tasks" / "main.yml")]
    assert main.index("install.yml") < main.index("service.yml")


def test_postgres_puts_the_metadata_store_in_the_same_database() -> None:
    variables = (ROLE / "vars" / "main.yml").read_text(encoding="utf-8")
    assert "'NOVAFABRIC_METADATA_BACKEND': 'postgres'" in variables
    assert "'NOVAFABRIC_METADATA_DSN': novafabric_postgres_dsn" in variables
    defaults = _load(ROLE / "defaults" / "main.yml")
    assert "novafabric_metadata_dsn" not in defaults


def test_an_upgrade_backs_up_then_stops_before_replacing_the_release() -> None:
    install = _load(ROLE / "tasks" / "install.yml")
    names = [t.get("name", "") for t in install]
    backup = next(
        i for i, t in enumerate(install) if (_command_args(t) or [])[:2] == ["backup", "create"]
    )
    stop = next(
        i
        for i, t in enumerate(install)
        if (t.get("ansible.builtin.systemd_service") or {}).get("state") == "stopped"
    )
    pip = next(i for i, t in enumerate(install) if "ansible.builtin.pip" in t)
    assert backup < stop < pip, names
    assert "novafabric_backup_before_upgrade" in str(install[backup]["when"])
    assert "novafabric_upgrading" in str(install[backup]["when"])
    assert "novafabric_upgrading" in str(install[stop]["when"])
    assert _runs_in_systemd(install[backup])
    assert "ReadWritePaths=" in str(install[backup]["ansible.builtin.command"]["argv"])
    assert _load(ROLE / "defaults" / "main.yml")["novafabric_backup_before_upgrade"] is True


# --------------------------------------------------------------------------- data safety


def test_nothing_removes_the_data_or_backup_directories() -> None:
    protected = (
        "novafabric_data_dir",
        "novafabric_home",
        "novafabric_backup_dir",
        "novafabric_audit",
    )
    for where, task in _all_tasks():
        module = task.get("ansible.builtin.file")
        if isinstance(module, Mapping) and module.get("state") == "absent":
            path = str(module.get("path", ""))
            assert not any(p in path for p in protected), f"{where}: removes {path}"
        assert "ansible.builtin.shell" not in task, f"{where}: use command/argv, not shell"


def test_restore_verifies_the_set_before_restoring() -> None:
    tasks = list(_walk_tasks(_load(ROLE / "tasks" / "restore.yml")))
    order = [
        " ".join(tokens[:2]) if tokens[0] == "backup" else tokens[0]
        for t in tasks
        if (tokens := _command_args(t))
    ]
    assert order.index("backup verify") < order.index("restore"), order
    restore = next(t for t in tasks if (tokens := _command_args(t)) and tokens[:1] == ["restore"])
    tokens = _command_args(restore) or []
    assert "--home" in tokens
    assert "--force" in tokens and "--restore-keys" in tokens  # both opt-in, from variables
    defaults = _load(ROLE / "defaults" / "main.yml")
    assert defaults["novafabric_restore_force"] is False
    assert defaults["novafabric_restore_keys"] is False


@pytest.mark.parametrize(
    ("entries", "force", "allowed"),
    [
        (0, False, True),  # empty or missing home
        (1, False, False),  # `nova restore` would refuse it, after the server was stopped
        (1, "false", False),
        (1, True, True),
        (1, "true", True),
    ],
)
def test_a_restore_nova_would_refuse_leaves_the_server_running(
    entries: int, force: bool | str, allowed: bool
) -> None:
    jinja2 = pytest.importorskip("jinja2")
    env = jinja2.Environment(undefined=jinja2.StrictUndefined)
    env.filters["bool"] = lambda v: str(v).strip().lower() in ("1", "true", "yes", "on")
    tasks = _load(ROLE / "tasks" / "restore.yml")
    stop = next(
        i
        for i, t in enumerate(tasks)
        if (t.get("ansible.builtin.systemd_service") or {}).get("state") == "stopped"
    )
    # Before the stop, and before anything is written to the host.
    (look,) = [t for t in tasks[:stop] if "ansible.builtin.find" in t]
    find = look["ansible.builtin.find"]
    assert find["paths"] == "{{ novafabric_home }}"
    # `nova restore` counts every entry, `.server-token` included.
    assert find["file_type"] == "any" and find["hidden"] is True
    assert not find.get("recurse")
    (guard,) = [
        t
        for t in tasks[:stop]
        if look["register"] in str(t.get("ansible.builtin.assert", ""))
    ]
    writes = [i for i, t in enumerate(tasks) if "ansible.builtin.copy" in t]
    assert tasks.index(look) < tasks.index(guard) < min([stop, *writes])
    values = {look["register"]: {"matched": entries}, "novafabric_restore_force": force}
    holds = all(
        env.compile_expression(expr)(**values)
        for expr in guard["ansible.builtin.assert"]["that"]
    )
    assert holds is allowed
    assert "novafabric_restore_force=true" in guard["ansible.builtin.assert"]["fail_msg"]


def test_a_failed_restore_names_the_step_and_leaves_the_service_stopped() -> None:
    (block,) = [t for t in _load(ROLE / "tasks" / "restore.yml") if "block" in t]
    message = str(block["rescue"][0]["ansible.builtin.fail"]["msg"])
    assert "ansible_failed_task.name" in message
    assert "left stopped" in message


# --------------------------------------------------------------------------- real CLI


def test_the_role_runs_nova_commands() -> None:
    found = _nova_invocations()
    words = {" ".join(w) for _, w, _ in found}
    assert {"server start", "db upgrade", "backup create", "backup verify", "restore"} <= words


@pytest.mark.parametrize(
    ("where", "words", "flags"), _nova_invocations(), ids=lambda v: str(v)[:60]
)
def test_every_nova_command_resolves_against_the_cli(
    where: str, words: list[str], flags: list[str]
) -> None:
    command = _resolve(words)
    unknown = sorted(set(flags) - _option_names(command))
    assert not unknown, f"{where}: nova {' '.join(words)} has no {unknown}"


# --------------------------------------------------------------------------- CI


def test_the_ci_job_lints_and_syntax_checks_every_playbook() -> None:
    doc = _load(WORKFLOW)
    (job,) = doc["jobs"].values()
    assert job["runs-on"] == "ubuntu-24.04"
    run = "\n".join(step.get("run", "") for step in job["steps"])
    assert "ansible-lint" in run and "--syntax-check" in run
    for playbook in PLAYBOOKS:
        assert playbook in run, playbook


# --------------------------------------------------------------------------- licensing


_PLUGIN_DIRS = {"library", "module_utils", "plugins"}


def test_the_role_ships_no_python_plugins() -> None:
    # The one exception runs beside the role, by hand; Ansible never loads it.
    check = ANSIBLE / "ci" / "proxy_check.py"
    assert not re.search(r"^\s*(import|from) ansible", check.read_text("utf-8"), re.MULTILINE)
    python = sorted(
        p.relative_to(REPO).as_posix() for p in ANSIBLE.rglob("*.py") if p != check
    )
    assert not python, f"no Python in deploy/ansible/ (Ansible is GPL-3.0): {python}"
    plugin_dirs = sorted(
        p.relative_to(REPO).as_posix()
        for p in ANSIBLE.rglob("*")
        if p.is_dir() and (p.name in _PLUGIN_DIRS or p.name.endswith("_plugins"))
    )
    assert not plugin_dirs, f"no plugin directories in deploy/ansible/: {plugin_dirs}"
    cfg = (ANSIBLE / "ansible.cfg").read_text(encoding="utf-8")
    assert "_plugins" not in cfg and "library" not in cfg and "module_utils" not in cfg


def test_ansible_is_not_a_python_dependency() -> None:
    lock = (REPO / "uv.lock").read_text(encoding="utf-8")
    pyproject = (REPO / "pyproject.toml").read_text(encoding="utf-8")
    for package in ("ansible", "ansible-core", "ansible-lint"):
        assert f'name = "{package}"' not in lock, f"{package} is in uv.lock"
        assert re.search(rf'["\']{re.escape(package)}\s*[<>=~!;\[\]"\']', pyproject) is None, (
            f"{package} is in pyproject.toml"
        )


@pytest.mark.parametrize(("backend", "profile"), [("sqlite", "local"), ("postgres", "pg")])
def test_the_default_backup_profile_covers_the_database(backend: str, profile: str) -> None:
    # Only the `pg` profile dumps Postgres, so `local` there backs up no database.
    jinja2 = pytest.importorskip("jinja2")
    default = _load(ROLE / "defaults" / "main.yml")["novafabric_backup_profile"]
    rendered = jinja2.Environment().from_string(default).render(novafabric_backend=backend)
    assert rendered.strip() == profile


# --------------------------------------------------------------------- reinstall over data


def _takes_reinstall_backup(record: str | None, **settings: Any) -> bool:
    """Evaluate the role's own expressions for the backup taken after the install."""
    jinja2 = pytest.importorskip("jinja2")
    env = jinja2.Environment(undefined=jinja2.StrictUndefined)
    env.filters["bool"] = lambda v: str(v).strip().lower() in ("1", "true", "yes", "on")
    env.filters["b64decode"] = lambda v: base64.b64decode(v).decode()
    install = _load(ROLE / "tasks" / "install.yml")
    (fact,) = [
        t
        for t in install
        if "novafabric_recorded_release" in (t.get("ansible.builtin.set_fact") or {})
    ]
    (backup,) = [
        t
        for t in install[install.index(fact) :]
        if (_command_args(t) or [])[:2] == ["backup", "create"]
    ]
    slurped = {} if record is None else {"content": base64.b64encode(record.encode()).decode()}
    values: dict[str, Any] = {
        "novafabric_version": "0.2.0",
        "novafabric_upgrading": False,
        "novafabric_backup_before_upgrade": True,
        "novafabric_recorded_release_file": slurped,
        **settings,
    }
    template = fact["ansible.builtin.set_fact"]["novafabric_recorded_release"]
    values["novafabric_recorded_release"] = env.from_string(template).render(values).strip()
    return all(env.compile_expression(expr)(**values) for expr in backup["when"])


@pytest.mark.parametrize(
    ("record", "settings", "expected"),
    [
        # uninstall.yml keeps the data and removes the virtualenv; so does a broken pip run
        ("0.1.0 sqlite\n", {}, True),
        (None, {}, False),  # fresh host: nothing to back up
        ("0.2.0 sqlite\n", {}, False),  # same release: the migrations change nothing
        ("0.1.0 sqlite\n", {"novafabric_upgrading": True}, False),  # already backed up
        ("0.1.0 sqlite\n", {"novafabric_backup_before_upgrade": False}, False),
        ("0.1.0 sqlite\n", {"novafabric_backup_before_upgrade": "false"}, False),
    ],
)
def test_data_of_another_release_is_backed_up_when_none_is_installed(
    record: str | None, settings: dict[str, Any], expected: bool
) -> None:
    assert _takes_reinstall_backup(record, **settings) is expected


def test_the_reinstall_backup_runs_after_the_install_and_before_the_migrations() -> None:
    install = _load(ROLE / "tasks" / "install.yml")
    pip = next(i for i, t in enumerate(install) if "ansible.builtin.pip" in t)
    backups = [
        i for i, t in enumerate(install) if (_command_args(t) or [])[:2] == ["backup", "create"]
    ]
    assert len(backups) == 2 and backups[0] < pip < backups[1], backups
    # install.yml runs before service.yml (which migrates): pinned by the migration test.
    assert _runs_in_systemd(install[backups[1]])
    read = next(t for t in install if "ansible.builtin.slurp" in t)
    assert read["ansible.builtin.slurp"]["src"] == "{{ novafabric_migration_record_path }}"


def test_the_install_task_hides_a_mirror_url_with_credentials() -> None:
    [pip] = [task for _, task in _all_tasks() if "ansible.builtin.pip" in task]
    # The expression Ansible's `search` test applies to the arguments pip is given.
    pattern = str(pip["no_log"]).split("search('", 1)[1].split("')", 1)[0]
    pattern = pattern.replace("\\\\", "\\")

    assert re.search(pattern, "--index-url https://user:secret@mirror.example/simple")
    assert re.search(pattern, "--index-url https://token@mirror.example/simple")
    assert not re.search(pattern, "--index-url https://mirror.example/simple")
    assert not re.search(pattern, "")
