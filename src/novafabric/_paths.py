"""Central path resolution for all NovaFabric data directories.

All default paths derive from :func:`nova_home`, which reads ``NOVAFABRIC_HOME``
(defaults to ``~/.novafabric``).  Individual paths can still be overridden via
their own env vars.

Resolution order for every home-relative path: the path's own override env var
(where one exists) > ``$NOVAFABRIC_HOME/<name>`` > ``~/.novafabric/<name>``. Never
write ``Path.home() / ".novafabric"`` in ``src/``: add a helper here instead. The
few deliberately user-global locations (``~/.config/novafabric``, the XDG
``~/.local/share/novafabric`` legacy seal stores, ``./.novafabric`` project
directories) are not under this home and say so where they are defined. The
hash-chained audit log follows this home when ``NOVAFABRIC_HOME`` is set and
falls back to the XDG data directory otherwise
(:func:`novafabric.audit.resolve_audit_log_path`).

Environment variables
---------------------
``NOVAFABRIC_HOME``
    Base directory for all internal NovaFabric data.
    Default: ``~/.novafabric``

``NOVAFABRIC_DB_PATH``
    Asset registry SQLite database path (registry and lineage index only).
    Default: ``$NOVAFABRIC_HOME/registry.db``

``NOVAFABRIC_METADATA_DB_PATH``
    MetadataStore SQLite database path (runtime store and ``nova db upgrade``).
    Default: ``$NOVAFABRIC_HOME/metadata.db``. ``NOVAFABRIC_DB_PATH`` no longer
    selects it (L20): that variable names the registry DB.

``NOVAFABRIC_PROMOTE_SIGNERS``
    Maker-checker signer trust list (ADR-0312).
    Default: ``$NOVAFABRIC_HOME/promote-signers.yaml``

Legal holds (no own override)
    One store for ``nova hold`` and ``/api/holds``:
    ``$NOVAFABRIC_HOME/registries/<registry>/holds.jsonl``.

``NOVAFABRIC_EVIDENCE_TRUSTED_KEYS``
    Evidence-bundle signer trust list read by ``nova serve`` (PEM public keys).
    Default: ``$NOVAFABRIC_HOME/evidence-trusted-keys.pem``

``NOVAFABRIC_CAPSULE_DIR``
    Default capsule storage directory.
    Default: ``$NOVAFABRIC_HOME/capsules``

``NOVAFABRIC_DASHBOARD_AUDIT_FILE``
    Dashboard mutation audit log path.
    Default: ``$NOVAFABRIC_HOME/dashboard-audit.jsonl``
"""

from __future__ import annotations

import errno
import os
import re
from pathlib import Path

#: ``scheme:/``: ``Path`` folds the ``//`` of a URL into one slash. A one-letter
#: scheme is a drive letter, not a URL.
_URL = re.compile(r"\s*[A-Za-z][A-Za-z0-9+.\-]+:/")


def looks_like_url(value: str | Path) -> bool:
    """Whether *value*, given where a local path is expected, is a URL.

    Such a value may hold a password, so it is neither shown nor created.
    """
    return _URL.match(str(value)) is not None


def abbreviate_home(path: str, home: str) -> str:
    """*path* with a leading *home* replaced by ``~``, for paths written to a capsule.

    Only whole path components match: ``/home/bob`` leaves ``/home/bobby`` and
    ``/mnt/home/bob`` alone. A home of ``/`` (a container user without one)
    abbreviates nothing.
    """
    home = home.rstrip(os.sep)
    if not home:
        return path
    return re.sub(rf"^{re.escape(home)}(?={re.escape(os.sep)}|$)", "~", path)


def current_dir() -> Path | None:
    """The working directory, or ``None`` when it no longer exists.

    Read it before the workload runs, which may remove or rename it.
    """
    try:
        return Path.cwd()
    except OSError:
        return None


def absolute_path(path: Path) -> Path:
    """*path* against the current working directory, so a later ``chdir`` does not move it.

    ``..`` and links are left as they are. A relative *path* stays relative when the
    working directory has no absolute name that reaches it: it was removed, or a
    parent of it cannot be searched.
    """
    if path.is_absolute():
        return path
    try:
        cwd = Path.cwd()
        if not os.path.samestat(os.stat(cwd), os.stat(os.curdir)):
            return path
    except OSError:
        return path
    return cwd / path


#: Variables naming a local path that a process inside a captured workload may read.
_WORKLOAD_PATH_ENV = (
    "NOVAFABRIC_HOME",
    "NOVAFABRIC_DB_PATH",
    "NOVAFABRIC_EVIDENCE_DIR",
    "NOVAFABRIC_METADATA_DB_PATH",
    "NOVAFABRIC_SPOOL_DIR",
    "NOVAFABRIC_URL_REGISTRY",
)


def absolute_path_env(env: dict[str, str]) -> None:
    """Make the relative paths in *env* absolute, in place, for a process that may
    start in, or move to, another directory.

    Blank values, ``~`` values and URLs are not paths relative to this directory.
    """
    for name in _WORKLOAD_PATH_ENV:
        value = env.get(name, "")
        if value.strip() and not value.startswith("~") and not looks_like_url(value):
            env[name] = str(absolute_path(Path(value)))


def recorded_working_directory(cwd: Path | None) -> str:
    """A capsule's ``working_directory`` for *cwd*, ``"unknown"`` for ``None``."""
    return "unknown" if cwd is None else abbreviate_home(str(cwd), str(Path.home()))


def nova_home() -> Path:
    """Root directory for all NovaFabric internal data.

    Override with ``NOVAFABRIC_HOME``; defaults to ``~/.novafabric``.
    """
    env = os.environ.get("NOVAFABRIC_HOME")
    return Path(env) if env else Path.home() / ".novafabric"


def unwritable_home_hint(exc: OSError | None, path: str | Path | None = None) -> str:
    """What to do about *exc* when NovaFabric's own directory cannot be written, else ``""``.

    *path* defaults to the path *exc* names. A path outside ``nova_home()`` was the
    user's choice, so moving the home directory would not help.
    """
    if exc is None or exc.errno not in (errno.EACCES, errno.EPERM, errno.EROFS):
        return ""
    named = path if path is not None else exc.filename
    if not isinstance(named, (str, Path)):
        return ""
    target, home = Path(os.path.abspath(named)), Path(os.path.abspath(nova_home()))
    if target != home and home not in target.parents:
        return ""
    return "Set NOVAFABRIC_HOME to a directory you can write to."


def seal_data_dir() -> Path:
    """The promote bundle store's base directory, resolved when asked.

    The default ``--data-dir`` of the ``nova seal`` commands, and the directory the
    ``/v0/seal/*`` server routes and the dashboard's ``/api/seal/*`` routes read and
    write: one rule for every surface, so a proposal made on the command line is the one
    they show.

    ``$NOVAFABRIC_HOME`` when it is set, else ``$XDG_DATA_HOME/novafabric`` when that is an
    absolute path, else ``~/.local/share/novafabric``. With neither variable set this is the
    directory those commands have always used. Resolved at call time, so a process that
    changes ``HOME`` or either variable is followed.
    """
    if os.environ.get("NOVAFABRIC_HOME"):
        return nova_home()
    xdg = os.environ.get("XDG_DATA_HOME", "")
    if xdg and Path(xdg).is_absolute():
        return Path(xdg) / "novafabric"
    return Path.home() / ".local" / "share" / "novafabric"


def seal_fallback_data_dirs(data_dir: Path) -> tuple[Path, ...]:
    """The older directories the promote bundle store reads alongside *data_dir*.

    Earlier releases kept bundles in two other places: ``~/.novafabric`` (the server and
    the dashboard) and ``~/.local/share/novafabric`` (the command line, which ignored
    ``XDG_DATA_HOME``). Both are read and never written; ``nova seal migrate-bundles``
    copies what they hold into *data_dir*. Empty when ``NOVAFABRIC_HOME`` is set (that
    home is the whole state) and when *data_dir* is not :func:`seal_data_dir`, so a
    directory the caller named is read on its own.
    """
    if os.environ.get("NOVAFABRIC_HOME") or data_dir != seal_data_dir():
        return ()
    older = (nova_home(), Path.home() / ".local" / "share" / "novafabric")
    return tuple(dict.fromkeys(path for path in older if path != data_dir))


def user_config_dir() -> Path:
    """``~/.config/novafabric``, resolved when asked (server config, stored credentials)."""
    return Path.home() / ".config" / "novafabric"


def keys_dir() -> Path:
    """Local signing-key store: ``$NOVAFABRIC_HOME/keys``."""
    return nova_home() / "keys"


#: File name ``nova init`` gives the evidence-signing key (and ``.pub.pem`` its public half).
EVIDENCE_KEY_NAME = "signing_key.pem"

#: Name earlier ``nova serve`` / server exports auto-generated their key under.
LEGACY_EVIDENCE_KEY_NAME = "local-key.pem"


def local_key_path() -> Path:
    """Default evidence-signing key: ``$NOVAFABRIC_HOME/keys/signing_key.pem``.

    The key ``nova init`` writes, so the CLI, the dashboard and the server sign with
    one key. A legacy ``keys/local-key.pem`` (auto-generated by earlier dashboard and
    server exports) is returned instead only when it exists and ``signing_key.pem``
    does not, so a deployment that pinned that key keeps signing with it.
    """
    keys = keys_dir()
    primary = keys / EVIDENCE_KEY_NAME
    legacy = keys / LEGACY_EVIDENCE_KEY_NAME
    if not primary.exists() and legacy.exists():
        return legacy
    return primary


def evidence_dir() -> Path:
    """Evidence-bundle directory.

    Override with ``NOVAFABRIC_EVIDENCE_DIR`` (blank counts as unset); falls back to
    ``$NOVAFABRIC_HOME/evidence``.
    """
    env = os.environ.get("NOVAFABRIC_EVIDENCE_DIR", "").strip()
    return Path(env) if env else nova_home() / "evidence"


def evidence_trusted_keys_path() -> tuple[Path, bool]:
    """Evidence-bundle signer trust list, and whether the operator named it explicitly.

    Override with ``NOVAFABRIC_EVIDENCE_TRUSTED_KEYS`` (blank counts as unset); falls
    back to ``$NOVAFABRIC_HOME/evidence-trusted-keys.pem``. A PEM file of Ed25519
    public keys, the format ``nova verify --public-key`` takes. An explicitly named
    file that is missing is an error for the caller; an absent default is "no anchor".
    """
    env = os.environ.get("NOVAFABRIC_EVIDENCE_TRUSTED_KEYS", "").strip()
    if env:
        return Path(env).expanduser(), True
    return nova_home() / "evidence-trusted-keys.pem", False


def tokens_path() -> Path:
    """Issued local-token file: ``$NOVAFABRIC_HOME/tokens.jsonl``."""
    return nova_home() / "tokens.jsonl"


def object_store_dir() -> Path:
    """Local object-store WAL directory: ``$NOVAFABRIC_HOME/object_store``."""
    return nova_home() / "object_store"


def collector_health_path() -> Path:
    """Collector health file: ``$NOVAFABRIC_HOME/collector-health.json``."""
    return nova_home() / "collector-health.json"


#: Environment variable naming the MetadataStore SQLite database (L20).
METADATA_DB_PATH_ENV = "NOVAFABRIC_METADATA_DB_PATH"


def metadata_db_path() -> Path:
    """Metadata-store SQLite path: the runtime store and the metadata migration track.

    Override with ``NOVAFABRIC_METADATA_DB_PATH`` (blank counts as unset); falls back
    to ``$NOVAFABRIC_HOME/metadata.db``. ``NOVAFABRIC_DB_PATH`` is deliberately NOT
    read here: it names the registry DB (:func:`registry_db_path`), and honouring it
    made ``nova db upgrade`` run the MetadataStore migrations against ``registry.db``.
    """
    env = os.environ.get(METADATA_DB_PATH_ENV, "").strip()
    return Path(env).expanduser() if env else nova_home() / "metadata.db"


def registry_db_path() -> Path:
    """Asset registry SQLite database path.

    Override with ``NOVAFABRIC_DB_PATH``; falls back to
    ``$NOVAFABRIC_HOME/registry.db``.
    """
    env = os.environ.get("NOVAFABRIC_DB_PATH")
    return Path(env) if env else nova_home() / "registry.db"


def promote_signers_path() -> Path:
    """Maker-checker signer trust list (ADR-0312).

    Override with ``NOVAFABRIC_PROMOTE_SIGNERS`` (blank counts as unset); falls back to
    ``$NOVAFABRIC_HOME/promote-signers.yaml``.
    """
    env = os.environ.get("NOVAFABRIC_PROMOTE_SIGNERS", "").strip()
    return Path(env) if env else nova_home() / "promote-signers.yaml"


def legal_holds_root() -> Path:
    """The one legal-hold store both writers use: ``$NOVAFABRIC_HOME/registries``.

    Each registry's ledger is ``<root>/<registry>/holds.jsonl``. It follows
    ``NOVAFABRIC_HOME`` rather than the shell's working directory, so a hold placed
    by ``nova hold`` and one placed through ``POST /api/holds`` land in the same file
    whatever directory or capsule base either process was started with. It is also
    where the default ``nova serve`` capsule base (``$NOVAFABRIC_HOME/capsules``)
    has always kept them. Readers additionally consult the pre-unification
    locations; see :mod:`novafabric.retention.holds`.
    """
    return nova_home() / "registries"


def serve_token_path() -> Path:
    """Serve session-token file: ``$NOVAFABRIC_HOME/.serve-token``.

    Persistent, not one-shot: an existing file is reused across restarts and
    outlives the process until something deletes it.
    """
    return nova_home() / ".serve-token"


def server_token_path() -> Path:
    """Local server auth token file (ADR-0184): ``$NOVAFABRIC_HOME/.server-token``."""
    return nova_home() / ".server-token"


def dashboard_audit_path() -> Path:
    """Dashboard mutation audit log path.

    Override with ``NOVAFABRIC_DASHBOARD_AUDIT_FILE``; falls back to
    ``$NOVAFABRIC_HOME/dashboard-audit.jsonl``.
    """
    env = os.environ.get("NOVAFABRIC_DASHBOARD_AUDIT_FILE")
    return Path(env) if env else nova_home() / "dashboard-audit.jsonl"


def capsule_dir_for_home(home: Path) -> Path:
    """The capsule store capture writes to, for a deployment rooted at *home*.

    ``NOVAFABRIC_CAPSULE_DIR`` (blank counts as unset) wins; otherwise
    ``<home>/capsules``. The one rule shared by capture (:func:`default_capsule_dir`)
    and every tool that is handed an explicit home (``nova backup --home``,
    ``nova restore --home``), so a capsule store outside the home (the Docker
    layout, ``/data/capsules``) is never silently skipped.
    """
    env = os.environ.get("NOVAFABRIC_CAPSULE_DIR", "").strip()
    return Path(env).expanduser() if env else home / "capsules"


def default_capsule_dir() -> Path:
    """Default capsule storage directory.

    Override with ``NOVAFABRIC_CAPSULE_DIR``; falls back to
    ``$NOVAFABRIC_HOME/capsules``.
    """
    return capsule_dir_for_home(nova_home())


def default_replays_dir() -> Path:
    """Default base directory for replay output: ``$NOVAFABRIC_HOME/replays``.

    The default of ``nova replay``, ``nova evidence attest-replay``, ``nova
    session replay``, ``nova diagnose --intervene|--search-root-cause`` and the
    library :class:`~novafabric.replay.ReplayEngine`; ``nova init`` creates it.
    Each replay lands in ``<this>/<replay-ulid>/``. Releases up to v0.106.0
    used ``./.novafabric/replays`` under the current directory, which wrote
    replay capsules into whatever checkout the command ran from (L29). Pass
    ``--output-dir`` (or ``base_dir=``) to choose another location.
    """
    return nova_home() / "replays"


def project_runs_dir() -> Path:
    """Project-local capsule directory: ``./.novafabric/runs`` under the CWD.

    Deliberately **not** under :func:`nova_home`. It is the default of the
    in-process ``CaptureOrchestrator`` and of ``nova api-proxy`` /
    ``nova mcp-proxy`` (``docs/README.md`` "Default storage paths"), and what
    the framework adapters fall back to when ``NOVAFABRIC_HOME`` is unset. The
    run-id resolver (``cli/_capsule_ref.py``) searches it as a fallback, so a
    bare run id written here is still found.
    """
    return Path.cwd() / ".novafabric" / "runs"


def adapter_default_runs_dir() -> Path:
    """Where a framework adapter writes capsules when given no ``data_dir``.

    ``$NOVAFABRIC_HOME/runs`` when ``NOVAFABRIC_HOME`` is set, otherwise
    :func:`project_runs_dir`. Note ``runs``, not ``capsules`` — this is *not*
    :func:`default_capsule_dir`; it is the documented SDK/adapter default, kept
    for compatibility. The single definition every adapter shares, so the
    run-id resolver's fallback list cannot drift from what the adapters write.

    An *empty* ``NOVAFABRIC_HOME`` is honoured as given (a relative ``runs``),
    exactly as the per-adapter expressions this replaced behaved.
    """
    # The working directory is read only when it is needed: it can have been removed.
    home = os.environ.get("NOVAFABRIC_HOME")
    return (project_runs_dir().parent if home is None else Path(home)) / "runs"


def dashboards_dir() -> Path:
    """Directory holding ADR-0235 dashboard and widget JSON files.

    Default: ``$NOVAFABRIC_HOME/dashboards``.

    Deliberately **outside any capsule directory**. Capsules are signed
    evidence and stay read-only — the same boundary ADR-0225 D2 drew for its
    query index. Dashboards are user-authored, frequently rewritten, and must
    never end up inside something whose digest is part of a proof.
    """
    return nova_home() / "dashboards"


def daemon_run_dir() -> Path:
    """Directory holding the capture-daemon unix socket and pidfile.

    Default: ``$NOVAFABRIC_HOME/run``. Created mode 0700 by the daemon.
    """
    return nova_home() / "run"


def daemon_socket_path() -> Path:
    """Unix socket the warm capture daemon listens on.

    Override with ``NOVAFABRIC_CAPTURE_SOCKET``; defaults to
    ``$NOVAFABRIC_HOME/run/capture.sock``.
    """
    env = os.environ.get("NOVAFABRIC_CAPTURE_SOCKET")
    return Path(env) if env else daemon_run_dir() / "capture.sock"


def spool_dir() -> Path:
    """Directory holding the local event spool the resident drain forwards from.

    ADR-0092 slice C. Override with ``NOVAFABRIC_SPOOL_DIR``; defaults to
    ``$NOVAFABRIC_HOME/spool``.
    """
    env = os.environ.get("NOVAFABRIC_SPOOL_DIR")
    return Path(env) if env else nova_home() / "spool"
