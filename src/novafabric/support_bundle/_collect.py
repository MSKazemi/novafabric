"""Collectors for the support bundle members (ADR-0187 D1).

Every collector is best-effort: a failing check is recorded as an error
string inside the member, never raised, so a broken install can still
produce a bundle (that is the whole point of the bundle).

All collected payloads pass through the redaction pipeline
(:mod:`novafabric.support_bundle._redact`) before serialization.
"""

from __future__ import annotations

import dataclasses
import os
import platform
import re
import stat as stat_module
import time
from importlib import metadata as importlib_metadata
from pathlib import Path
from typing import Any
from urllib.parse import unquote

import yaml

from novafabric import _bounded_yaml
from novafabric._dsn import password_keyword_spans, url_credential_spans
from novafabric.support_bundle._config import project_config
from novafabric.support_bundle._redact import (
    REDACTED,
    redact_line,
    redact_private_key_blocks,
    redact_value,
)
from novafabric.support_bundle._scrub import LocalIdentity, scrub_value


def default_server_config_path() -> Path:
    """Default server config location (ADR-0029), resolved when asked.

    Mirrors ``novafabric.server.config.default_config_path`` without importing the
    server stack, which requires the ``server`` extra.
    """
    return Path.home() / ".config" / "novafabric" / "server.yaml"


#: Env-var name prefixes included (names only, never values) in ``env.txt``.
_ENV_NAME_PREFIXES = ("NOVAFABRIC_", "NOVA_")

_EXTRA_MARKER_RE = re.compile(r"""extra\s*==\s*['"]([^'"]+)['"]""")
_DIST_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*")

#: Largest server config that is read into the bundle.
MAX_CONFIG_BYTES = 1024 * 1024

#: Largest size of the config with every alias written out, counted as one per
#: node plus the length of each scalar. A file without aliases stays under twice
#: its own size, so this only stops aliases that multiply what they repeat.
_MAX_CONFIG_EXPANDED = 4 * MAX_CONFIG_BYTES

#: Total byte budget for log content in the bundle (ADR-0187 bounded-log slice).
MAX_LOG_BYTES = 5 * 1024 * 1024

#: Bundle member recorded when no log files are found (honest empty state).
LOGS_README_MEMBER = "logs/README.txt"


def collect_doctor() -> dict[str, Any]:
    """Programmatic ``nova doctor --check-storage``: backend, schema version,
    migration state, row counts.

    An error text does not repeat an environment value: an unknown backend name is
    not quoted, and any other ``NOVAFABRIC_*``/``NOVA_*`` value in it is masked.
    """
    backend = os.environ.get("NOVAFABRIC_BACKEND", "sqlite")
    if backend not in ("sqlite", "postgres"):
        unknown = "NOVAFABRIC_BACKEND is set to something other than 'sqlite' or 'postgres'."
        return {"storage": {"ok": False, "error": unknown}}
    try:
        from novafabric.storage import get_backend

        info = get_backend()
        storage: dict[str, Any] = {"ok": True}
        storage.update(dataclasses.asdict(info.info()))
    except Exception as exc:  # noqa: BLE001 — best-effort diagnostics
        storage = {"ok": False, "error": _without_env_values(str(exc))}
    result: dict[str, Any] = redact_value({"storage": storage})
    return result


#: Environment values that name a mode, not anything private.
_PLAIN_ENV_VALUES = frozenset({"sqlite", "postgres", "filesystem", "true", "false"})


def _without_env_values(text: str) -> str:
    """*text* with every ``NOVAFABRIC_*``/``NOVA_*`` value in it replaced, and every
    part of a password that one of them holds: a driver quotes the part it could not
    read (``unexpected spaces found in "pa ss"``), not the DSN.

    Longest first, so that a value holding another one is taken out whole. Values
    under four characters are left: they would match ordinary words.
    """
    values = {
        value
        for name, value in os.environ.items()
        if name.startswith(_ENV_NAME_PREFIXES)
        and len(value) >= 4
        and value.lower() not in _PLAIN_ENV_VALUES
    }
    values |= {part for value in values for part in _password_parts(value)}
    for value in sorted(values, key=len, reverse=True):
        # An error often quotes a value as ``repr`` writes it.
        for spelling in (value, repr(value)[1:-1]):
            text = text.replace(spelling, REDACTED)
    return text


#: Where a driver may split a password that was not percent-encoded.
_PASSWORD_DELIMITERS_RE = re.compile(r"[\s/\\?#@:&=;,'\"\[\]]+")


def _password_parts(value: str) -> set[str]:
    """Each password in *value* and the pieces of it, of four characters or more."""
    parts: set[str] = set()
    spans = url_credential_spans(value) + password_keyword_spans(value, cut=True)
    for start, end in spans:
        password = value[start:end]
        for spelling in (password, unquote(password)):
            parts.add(spelling)
            parts.update(_PASSWORD_DELIMITERS_RE.split(spelling))
    return {p for p in parts if len(p) >= 4 and p.lower() not in _PLAIN_ENV_VALUES}


def collect_versions() -> dict[str, Any]:
    """App/Python/platform versions plus installed optional extras."""
    try:
        nova_version = importlib_metadata.version("novafabric")
    except importlib_metadata.PackageNotFoundError:
        nova_version = "unknown"
    return {
        "novafabric": nova_version,
        "python": platform.python_version(),
        "platform": {
            "system": platform.system(),
            "release": platform.release(),
            "machine": platform.machine(),
        },
        "installed_extras": _installed_extras(),
    }


def _installed_extras() -> list[str]:
    """Extras of the ``novafabric`` distribution whose requirements are all
    importable-installed, derived from ``importlib.metadata`` only."""
    try:
        requires = importlib_metadata.requires("novafabric") or []
    except importlib_metadata.PackageNotFoundError:
        return []
    extra_deps: dict[str, list[str]] = {}
    for req in requires:
        if ";" not in req:
            continue
        spec, marker = req.split(";", 1)
        extra_match = _EXTRA_MARKER_RE.search(marker)
        if not extra_match:
            continue
        name_match = _DIST_NAME_RE.match(spec.strip())
        if not name_match:
            continue
        extra_deps.setdefault(extra_match.group(1), []).append(name_match.group(0))
    installed: list[str] = []
    for extra, dists in sorted(extra_deps.items()):
        if all(_dist_installed(dist) for dist in dists):
            installed.append(extra)
    return installed


def _dist_installed(name: str) -> bool:
    try:
        importlib_metadata.version(name)
    except importlib_metadata.PackageNotFoundError:
        return False
    return True


def collect_env_names() -> str:
    """``env.txt`` body: NOVAFABRIC_*/NOVA_* environment-variable *names*
    only, one per line. Values are never read into the bundle (ADR-0187 D2)."""
    names = sorted(name for name in os.environ if name.startswith(_ENV_NAME_PREFIXES))
    return "\n".join(names) + ("\n" if names else "")


def collect_health() -> dict[str, Any]:
    """Best-effort local install health: data-dir and registry presence,
    capsule count. No capsule payloads (ADR-0187 D2)."""
    health: dict[str, Any] = {"ok": True}
    try:
        from novafabric._paths import default_capsule_dir, nova_home, registry_db_path

        home = nova_home()
        db = registry_db_path()
        capsules = default_capsule_dir()
        health["nova_home_exists"] = home.exists()
        health["registry_db_exists"] = db.exists()
        health["registry_db_size_bytes"] = db.stat().st_size if db.exists() else 0
        health["capsule_dir_exists"] = capsules.exists()
        health["capsule_count"] = (
            sum(1 for entry in capsules.iterdir() if entry.is_dir()) if capsules.exists() else 0
        )
    except Exception as exc:  # noqa: BLE001 — best-effort diagnostics
        health = {"ok": False, "error": _without_env_values(str(exc))}
    result: dict[str, Any] = redact_value(health)
    return result


def collect_recent_logs(
    window_hours: int,
    max_bytes: int = MAX_LOG_BYTES,
    log_dir: Path | None = None,
) -> dict[str, str]:
    """Bounded, redacted tails of recent ``*.log`` files (ADR-0187 follow-on).

    NovaFabric writes no log files by default, so collection is opt-in:
    the collector looks in *log_dir* if given, else ``$NOVAFABRIC_LOG_DIR``
    (read here only — no logging handlers are installed anywhere), else the
    ``$NOVAFABRIC_HOME/logs`` convention. Only regular ``*.log`` files
    modified within the last *window_hours* are considered (newest first); a
    symbolic link is never followed, so a link named ``*.log`` cannot pull a
    file from elsewhere (a key, a credentials file) into the bundle. Content
    is tail-truncated so the total raw bytes read stay within *max_bytes*;
    private-key blocks are redacted over the whole tail, then every line passes
    :func:`novafabric.support_bundle._redact.redact_line`.

    Returns a mapping of bundle member name (``logs/<file>.log``) to text.
    When no eligible log files exist, the single member
    ``logs/README.txt`` records "no log files found" (honest empty state).
    When an eligible file could not be read, or the byte budget was used up
    before reaching it, or the directory could not be listed,
    ``logs/README.txt`` says so instead of leaving it out silently.
    """
    if log_dir is None:
        env_dir = os.environ.get("NOVAFABRIC_LOG_DIR")
        if env_dir:
            log_dir = Path(env_dir)
        else:
            from novafabric._paths import nova_home

            log_dir = nova_home() / "logs"

    cutoff = time.time() - window_hours * 3600
    candidates: list[tuple[float, Path]] = []
    left_out: list[str] = []
    try:
        if log_dir.is_dir():
            # iterdir, not glob: glob reports an unlistable directory as empty.
            for entry in sorted(log_dir.iterdir()):
                if not entry.name.endswith(".log"):
                    continue
                try:
                    info = entry.lstat()
                except OSError:
                    left_out.append(f"{entry.name}: could not be read")
                    continue
                # lstat, not stat: a symlink (to a key, to /dev/zero) is skipped.
                if stat_module.S_ISREG(info.st_mode) and info.st_mtime >= cutoff:
                    candidates.append((info.st_mtime, entry))
    except OSError:
        candidates = []
        left_out = [f"{log_dir}: the log directory could not be listed"]

    members: dict[str, str] = {}
    budget = max_bytes
    for _mtime, entry in sorted(candidates, key=lambda item: item[0], reverse=True):
        if budget <= 0:
            left_out.append(f"{entry.name}: the {max_bytes}-byte log limit was already used")
            continue
        try:
            body, used = _redacted_tail(entry, budget)
        except OSError:
            left_out.append(f"{entry.name}: could not be read")
            continue
        members[f"logs/{entry.name}"] = body
        budget -= used
    if left_out:
        members[LOGS_README_MEMBER] = _left_out_readme(left_out)
    elif not members:
        return {LOGS_README_MEMBER: _no_logs_readme(log_dir, window_hours)}
    return members


#: How many left-out log files ``logs/README.txt`` names before it only counts them.
_MAX_LEFT_OUT_LISTED = 100


def _left_out_readme(left_out: list[str]) -> str:
    listed = left_out[:_MAX_LEFT_OUT_LISTED]
    if len(left_out) > len(listed):
        listed = [*listed, f"and {len(left_out) - len(listed)} more"]
    return "some recent logs are not in this bundle\n\n" + "\n".join(listed) + "\n"


def _no_logs_readme(log_dir: Path, window_hours: int) -> str:
    return (
        "no log files found\n"
        "\n"
        f"Searched: {log_dir}/*.log, modified within the last "
        f"{window_hours} hour(s).\n"
        "NovaFabric writes no log files by default; set "
        "NOVAFABRIC_LOG_DIR to point the support-bundle collector "
        "at a directory of *.log files.\n"
    )


def _redacted_tail(path: Path, budget: int) -> tuple[str, int]:
    """Last ``budget`` raw bytes of *path*, line-redacted, with a truncation
    marker when the file did not fit. Returns ``(text, raw_bytes_read)``.

    Opened with ``O_NOFOLLOW`` and re-checked as a regular file on the open
    descriptor, so a file swapped for a symlink after the directory scan is
    refused (``OSError``) rather than read.
    """
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat_module.S_ISREG(info.st_mode):
            raise OSError(f"not a regular file: {path.name}")
        size = info.st_size
        truncated = size > budget
        if truncated:
            handle.seek(size - budget)
        data = handle.read(budget)
    text = data.decode("utf-8", errors="replace")
    if truncated:
        # The first line after seeking mid-file is partial, and the line rules
        # need its start (the key name): drop it, even when it is all there is.
        text = text.partition("\n")[2]
    # A key body is only recognisable across lines, so this pass sees the whole tail.
    text = redact_private_key_blocks(text)
    lines = [redact_line(line) for line in text.splitlines()]
    body = "\n".join(lines) + ("\n" if lines else "")
    if truncated:
        shown = (
            f"showing the last {len(data)}"
            if body
            else f"no complete line within the last {len(data)}"
        )
        body = f"[truncated: {shown} of {size} bytes]\n" + body
    return body, len(data)


def _expands_beyond(root: yaml.Node, limit: int) -> bool:
    """Whether *root*, with every alias followed, is larger than *limit*.

    An alias is the same node object again, so walking the tree counts each
    use. The walk stops at the limit, which also ends a self-referencing anchor.
    """
    pending: list[yaml.Node] = [root]
    size = 0
    while pending:
        node = pending.pop()
        size += 1
        if isinstance(node, yaml.ScalarNode):
            size += len(node.value)
        elif isinstance(node, yaml.SequenceNode):
            pending.extend(node.value)
        elif isinstance(node, yaml.MappingNode):
            for key, value in node.value:
                pending.append(key)
                pending.append(value)
        if size > limit:
            return True
    return False


def collect_redacted_config(
    config_path: Path | None = None,
    identity: LocalIdentity | None = None,
) -> str | None:
    """Redacted server config YAML, or ``None`` if there is none to include.

    Only the settings :mod:`._config` lists are shown, each as its rule allows;
    a key nothing lists is counted. A config that cannot be read, parsed or redacted is omitted
    entirely rather than included raw (deny-by-default, ADR-0187 D3), and never
    stops the bundle. The error text is dropped too: it can quote the file.
    Home paths, user names in
    paths and this host's name are then scrubbed (:mod:`._scrub`) — on the
    parsed values, before dumping, because the YAML dumper may fold a long path
    across lines where a text-level rewrite would miss it.
    """
    path = config_path or default_server_config_path()
    try:
        if not stat_module.S_ISREG(path.stat().st_mode):
            return None
        with path.open("rb") as handle:
            data = handle.read(MAX_CONFIG_BYTES + 1)
        if len(data) > MAX_CONFIG_BYTES:
            return None
        text = data.decode("utf-8")
        # Measured on the node graph, before values are built: a merge key
        # (``<<: *a``) already multiplies while PyYAML constructs the mapping.
        node = yaml.compose(text, Loader=_bounded_yaml.BoundedSafeLoader)
        if node is None or _expands_beyond(node, _MAX_CONFIG_EXPANDED):
            return None
        raw = _bounded_yaml.safe_load(text)
        if not isinstance(raw, dict):
            return None
        scrubbed = scrub_value(project_config(raw), identity or LocalIdentity.current())
        return yaml.safe_dump(scrubbed, sort_keys=True)
    # ValueError: bad encoding, or a YAML value PyYAML cannot build (2026-13-01).
    # RecursionError: a very deeply nested document.
    except (OSError, ValueError, RecursionError, yaml.YAMLError):
        return None
