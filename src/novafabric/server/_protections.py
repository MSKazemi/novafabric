"""Find a protection the operator asked for that is not on, before the server starts.

``nova server start``, its ``--workers`` processes and ``nova doctor --check-server``
all use this module, so they report the same problems. It looks for settings that read
as if a protection were on while nothing switches it on: a misspelt variable name, TLS
files or a step-up age without the switch, a second YAML block that replaces the first,
and a secret file that other users can read. Messages name settings and files, never a value.
"""

from __future__ import annotations

import difflib
import logging
import os
import re
import sqlite3
import stat
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    import yaml

    from novafabric.server.config import ServerConfig

logger = logging.getLogger(__name__)

__all__ = [
    "KNOWN_ENV",
    "UnprotectedStartError",
    "check_protections",
    "duplicate_yaml_keys",
    "exposed_secret_files",
    "is_service_link",
    "near_miss",
    "open_webhook_database_files",
    "protection_problems",
    "protection_warnings",
]

_RATE_LIMITS = "NOVAFABRIC_SERVER_RATE_LIMITS_"

#: Every variable with a server prefix that something reads
#: (``tests/server/test_server_protections.py`` compares it with the source).
KNOWN_ENV: Final[frozenset[str]] = frozenset(
    {
        "NOVA_TLS_CERT_PATH",
        "NOVA_TLS_ENABLED",
        "NOVA_TLS_KEY_PATH",
        "NOVAFABRIC_SERVER_ALLOWED_HOSTS",
        "NOVAFABRIC_SERVER_API_KEYS_ENFORCE_WORKSPACE_BINDING",
        "NOVAFABRIC_SERVER_BACKEND",
        "NOVAFABRIC_SERVER_BULK_MAX_ITEMS",
        "NOVAFABRIC_SERVER_CAPSULE_STORE_ALLOW_INSECURE_ENDPOINT",
        "NOVAFABRIC_SERVER_CAPSULE_STORE_BACKEND",
        "NOVAFABRIC_SERVER_CAPSULE_STORE_BUCKET",
        "NOVAFABRIC_SERVER_CAPSULE_STORE_ENDPOINT_URL",
        "NOVAFABRIC_SERVER_CAPSULE_STORE_MAX_CONCURRENT_DOWNLOADS",
        "NOVAFABRIC_SERVER_CAPSULE_STORE_PREFIX",
        "NOVAFABRIC_SERVER_CAPSULE_STORE_REQUIRE_OBJECT_LOCK",
        "NOVAFABRIC_SERVER_CONFIG",
        "NOVAFABRIC_SERVER_DB_PATH",
        "NOVAFABRIC_SERVER_DEMO_DEVICE_GRANT",
        "NOVAFABRIC_SERVER_HOST",
        "NOVAFABRIC_SERVER_INGEST_MAX_CONCURRENT_UNPACK",
        "NOVAFABRIC_SERVER_INGEST_MAX_INFLIGHT_UPLOAD_BYTES",
        "NOVAFABRIC_SERVER_INGEST_MAX_UPLOAD_BYTES",
        "NOVAFABRIC_SERVER_INGEST_SPOOL_CHUNK_BYTES",
        "NOVAFABRIC_SERVER_INGEST_ZIP_MAX_ENTRIES",
        "NOVAFABRIC_SERVER_INGEST_ZIP_MAX_RATIO",
        "NOVAFABRIC_SERVER_INGEST_ZIP_MAX_UNCOMPRESSED_BYTES",
        "NOVAFABRIC_SERVER_INSECURE_NO_AUTH",
        "NOVAFABRIC_SERVER_I_ACCEPT_SHARED_CAPSULE_STORE",
        "NOVAFABRIC_SERVER_I_KNOW_THIS_IS_PUBLIC",
        "NOVAFABRIC_SERVER_LOG_FORMAT",
        "NOVAFABRIC_SERVER_MAX_BODY_BYTES",
        "NOVAFABRIC_SERVER_MAX_INFLIGHT_BODY_BYTES",
        "NOVAFABRIC_SERVER_METRICS_EXEMPT",
        "NOVAFABRIC_SERVER_PAGINATION_LEGACY_OFFSET_CURSORS",
        "NOVAFABRIC_SERVER_PORT",
        "NOVAFABRIC_SERVER_REPLAYS_ALLOW_MOCKED",
        "NOVAFABRIC_SERVER_REPLAYS_MAX_CONCURRENT",
        "NOVAFABRIC_SERVER_SCIM_ENABLED",
        "NOVAFABRIC_SERVER_SELF_TRACING",
        "NOVAFABRIC_SERVER_SELF_TRACING_ENDPOINT",
        "NOVAFABRIC_SERVER_STEP_UP_ENABLED",
        "NOVAFABRIC_SERVER_STEP_UP_MAX_AGE_SECONDS",
        "NOVAFABRIC_SERVER_TOKEN",
        "NOVAFABRIC_SERVER_URL",
        "NOVAFABRIC_SERVER_USAGE_ACCUMULATOR_MAX_ENTRIES",
        "NOVAFABRIC_SERVER_USAGE_FLUSH_INTERVAL_S",
        "NOVAFABRIC_SERVER_USAGE_LEDGER_RETENTION_MONTHS",
        "NOVAFABRIC_SERVER_USAGE_METERING_ENABLED",
        "NOVAFABRIC_SERVER_USAGE_ROLLUP_RETENTION_MONTHS",
        "NOVAFABRIC_SERVER_WEBHOOKS_ALLOW_INSECURE_URL",
        "NOVAFABRIC_SERVER_WEBHOOKS_DELIVERY_RETENTION_DAYS",
        "NOVAFABRIC_SERVER_WEBHOOKS_DELIVERY_RETENTION_ROWS",
        "NOVAFABRIC_SERVER_WEBHOOKS_ENABLED",
        "NOVAFABRIC_SERVER_WEBHOOKS_MAX_ATTEMPTS",
        "NOVAFABRIC_SERVER_WEBHOOKS_QUEUE_MAX",
        "NOVAFABRIC_SERVER_WEBHOOKS_TIMEOUT_S",
        f"{_RATE_LIMITS}AUDIT_THRESHOLD_REJECTIONS",
        f"{_RATE_LIMITS}AUDIT_WINDOW_SECONDS",
        f"{_RATE_LIMITS}ENABLED",
        *(f"{_RATE_LIMITS}{c}_{v}" for c in ("INGEST", "READ", "ADMIN") for v in ("RATE", "BURST")),
    }
)

_PREFIXES = ("NOVAFABRIC_SERVER_", "NOVA_TLS_")
#: An unknown variable here is refused, as an unknown key of the same YAML block is.
_STRICT_PREFIXES = (
    "NOVA_TLS_",
    "NOVAFABRIC_SERVER_TLS_",
    "NOVAFABRIC_SERVER_STEP_UP_",
    "NOVAFABRIC_SERVER_API_KEYS_",
)
#: What Kubernetes sets in every pod for each Service of the namespace, by name.
_SERVICE_LINK = re.compile(r"_SERVICE_(HOST|PORT(_\w+)?)$|_PORT_\d+_(TCP|UDP|SCTP)(_\w+)?$")
#: The value of the plain ``<SERVICE>_PORT`` variable, whose name proves nothing.
_SERVICE_ADDRESS = re.compile(r"(tcp|udp|sctp)://", re.IGNORECASE)


class UnprotectedStartError(ValueError):
    """The settings read as if a protection were on, and nothing switches it on."""


def near_miss(key: str, name: str) -> bool:
    """True when *key* is one slip from *name*, ignoring case, ``_`` and ``-``.

    One slip is a character added, dropped or changed, or two neighbours swapped.
    A similarity ratio would not do: ``tools`` scores above ``tsl`` against ``tls``.
    """
    a, b = (text.lower().replace("_", "").replace("-", "") for text in (key, name))
    start = 0
    while start < min(len(a), len(b)) and a[start] == b[start]:
        start += 1
    a, b = a[start:], b[start:]
    swapped = len(a) > 1 and len(b) > 1 and a[1::-1] == b[:2] and a[2:] == b[2:]
    return a == b or a[1:] == b or a == b[1:] or a[1:] == b[1:] or swapped


def is_service_link(name: str, value: str) -> bool:
    """True when Kubernetes set *name* for a Service, and no operator did.

    A Service called ``nova-tls`` sets ``NOVA_TLS_PORT=tcp://10.0.0.1:443``, and one called
    ``novafabric-server`` sets ``NOVAFABRIC_SERVER_PORT``, which the server reads.
    """
    if _SERVICE_LINK.search(name):
        return True
    return name.endswith("_PORT") and _SERVICE_ADDRESS.match(value.strip()) is not None


def _unknown_env(environ: Mapping[str, str]) -> tuple[list[str], list[str]]:
    """Set variables nothing reads: ``(refused, ignored)``, each with the closest name."""
    refused: list[str] = []
    ignored: list[str] = []
    strict_names = [name for name in KNOWN_ENV if name.startswith(_STRICT_PREFIXES)]
    for name in sorted(environ):
        if not name.startswith(_PREFIXES) or name in KNOWN_ENV or not environ[name].strip():
            continue
        if is_service_link(name, environ[name]):
            continue
        twin = name.replace("NOVAFABRIC_SERVER_TLS_", "NOVA_TLS_", 1)
        closest = difflib.get_close_matches(twin, sorted(KNOWN_ENV), 1, 0)[0]
        line = f"{name} (did you mean {closest}?)"
        strict = name.startswith(_STRICT_PREFIXES) or any(near_miss(name, s) for s in strict_names)
        (refused if strict else ignored).append(line)
    return refused, ignored


def protection_problems(
    config: ServerConfig, environ: Mapping[str, str] | None = None
) -> list[str]:
    """Reasons not to start: TLS, step-up or key binding reads as on and is off."""
    problems = [
        f"{name} is not a variable the server reads"
        for name in _unknown_env(os.environ if environ is None else environ)[0]
    ]
    for block, what, variable in (
        ("tls", "the listener would serve plain HTTP", "NOVA_TLS_ENABLED"),
        ("step_up", "no fresh sign-in would be asked for", "NOVAFABRIC_SERVER_STEP_UP_ENABLED"),
    ):
        settings = getattr(config, block)
        # ``key: null`` asks for nothing.
        stated = {k for k in settings.model_fields_set if getattr(settings, k) is not None}
        if stated and "enabled" not in stated:
            keys = ", ".join(f"{block}.{key}" for key in sorted(stated))
            problems.append(
                f"{keys} set but {block}.enabled is not, so {what}; set {block}.enabled "
                f"({variable}) to true, or to false if that is meant"
            )
    return problems


def protection_warnings(
    config: ServerConfig, environ: Mapping[str, str] | None = None, *, files: bool = True
) -> list[str]:
    """What is worth a warning at start: ignored variables, inert limits, open files.

    Without *files* the secret files are left out (``nova doctor`` has its own check).
    """
    from novafabric.server.api_keys import RotateOverlapError, rotate_overlap_from_env

    ignored = _unknown_env(os.environ if environ is None else environ)[1]
    warnings = [f"{name} is not a variable the server reads; it is ignored" for name in ignored]
    limits = config.rate_limits
    default = type(limits)()
    # A variable sets a rate inside the class block, which this block does not record.
    stated = {
        name
        for name in type(limits).model_fields
        if getattr(limits, name) != getattr(default, name)
    }
    stated |= limits.model_fields_set
    if stated and "enabled" not in stated:
        keys = ", ".join(f"rate_limits.{key}" for key in sorted(stated))
        warnings.append(
            f"{keys} set but rate_limits.enabled is not, so no rate limit or quota applies"
        )
    try:
        rotate_overlap_from_env()
    except RotateOverlapError as exc:
        warnings.append(f"{exc}; API keys cannot be rotated until it is corrected")
    if not config.api_keys.enforce_workspace_binding and (bound := _bound_keys(config.db_path)):
        warnings.append(
            f"{bound} API key(s) name a workspace, but api_keys.enforce_workspace_binding is off, "
            "so none of them is limited to it "
            "(NOVAFABRIC_SERVER_API_KEYS_ENFORCE_WORKSPACE_BINDING=true)"
        )
    if files:
        warnings.extend(exposed_secret_files(config))
    return warnings


def _bound_keys(db_path: str | None) -> int:
    """Unrevoked API keys that name a workspace; 0 when the registry cannot say.

    Nothing is written or created.
    """
    from novafabric import _paths
    from novafabric._sqlite_snapshot import read_without_writing

    try:
        database = (Path(db_path) if db_path else _paths.registry_db_path()).resolve()
        if not database.is_file():
            return 0
        return int(
            read_without_writing(
                database,
                lambda conn: conn.execute(
                    "SELECT COUNT(*) FROM api_keys"
                    " WHERE workspace IS NOT NULL AND revoked_at IS NULL"
                ).fetchone()[0],
            )
        )
    # No such table, not readable, or a link loop (RuntimeError before 3.13): the start
    # reports that.
    except (sqlite3.Error, OSError, RuntimeError):
        return 0


def check_protections(config: ServerConfig) -> None:
    """Refuse to start on :func:`protection_problems`; log :func:`protection_warnings`.

    Raises:
        UnprotectedStartError: a protection reads as on and is off.
    """
    if problems := protection_problems(config):
        raise UnprotectedStartError("Refusing to start: " + "; ".join(problems))
    for warning in protection_warnings(config):
        logger.warning("%s", warning)


def exposed_secret_files(config: ServerConfig) -> list[str]:
    """One line for each secret file of the server that group or others can open."""
    from novafabric import _paths
    from novafabric.server.webhooks import KEK_PATH_ENV

    candidates = [("the server token file", _paths.server_token_path())]
    if config.offline_key_path and not config.offline_key_path.endswith(".pub"):
        candidates.append(("the offline signing key", Path(config.offline_key_path)))
    if kek := os.environ.get(KEK_PATH_ENV, "").strip():
        candidates.append(("the webhook key-encryption key", Path(kek)))
    label = "the registry database, which holds webhook secrets,"
    candidates.extend((label, path) for path in open_webhook_database_files(config.db_path))
    lines = []
    for label, path in candidates:
        try:
            mode = stat.S_IMODE(path.stat().st_mode)
        except OSError:  # absent or out of reach: using it fails on its own
            continue
        if mode & 0o077:
            lines.append(f"{label} {path} is open to other users (mode {mode:#o}); chmod 600 it")
    return lines


def open_webhook_database_files(db_path: str | None) -> list[Path]:
    """The registry's files that group or others can open, when it holds a webhook.

    Its rows are secret only then: webhook URLs and, without a key-encryption key, signing
    secrets. Nothing is written, and an owner-only database is not read.
    """
    from novafabric import _paths
    from novafabric._sqlite_snapshot import read_without_writing

    database = (Path(db_path) if db_path else _paths.registry_db_path()).resolve()
    found = []
    for path in (database, *(Path(f"{database}{end}") for end in ("-wal", "-shm"))):
        try:
            if path.stat().st_mode & 0o077:
                found.append(path)
        except OSError:  # absent or out of reach: using it fails on its own
            continue
    try:
        holds_one = bool(found) and read_without_writing(
            database, lambda conn: conn.execute("SELECT 1 FROM webhooks").fetchone() is not None
        )
    except (sqlite3.Error, OSError):  # no such table, or not readable: the start reports that
        return []
    return found if holds_one else []


def duplicate_yaml_keys(node: yaml.Node | None, prefix: str = "") -> list[str]:
    """Dotted paths of the keys one mapping of *node* holds twice.

    YAML keeps the last value, so a second ``tls:`` block silently replaces the first.
    """
    import yaml

    found: list[str] = []
    if isinstance(node, yaml.MappingNode):
        seen: set[str] = set()
        for key, value in node.value:
            if not isinstance(key, yaml.ScalarNode):
                continue
            path = f"{prefix}{key.value}"
            if path in seen and path not in found and key.value != "<<":
                found.append(path)
            seen.add(path)
            found.extend(p for p in duplicate_yaml_keys(value, f"{path}.") if p not in found)
    return found
