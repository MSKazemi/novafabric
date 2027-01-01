"""CLI command group: `nova server`.

Subcommands:
  nova server start          — Start the multi-user REST API server (ADR-0017/ADR-0029).
  nova server issue-token    — Issue an offline ed25519 JWT (ADR-0018).
  nova server revoke-token   — Revoke an offline token by token ID.
  nova server assign-role    — Assign a role to a subject (role_assignments table).
  nova server flush-jwks-cache — Flush the JWKS cache on the running server.
  nova server saml-metadata  — Emit this SP's SAML metadata XML (ADR-0138, experimental).
  nova server api-key create|list|revoke|rotate — Manage first-class API keys (ADR-0193).
  nova server usage reconcile|export — Usage drift reconciliation + chargeback export
                             (ADR-0208 P2, experimental; see cli/server_usage.py).

Install the [server] extra to use: pip install novafabric[server]
"""

from __future__ import annotations

import contextlib
import os
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Literal, Optional

import typer

from novafabric import _paths as _nf_paths
from novafabric._safe_path import atomic_write_bytes
from novafabric._token_env import UnusableTokenError, check_header_token, read_token_env
from novafabric.cli._markup import safe
from novafabric.cli._path_arg import (
    bind_host_problem,
    non_empty_path,
    require_local_path,
    require_sqlite_database,
    require_text,
    require_utf8,
    sqlite_file_problem,
    unlistable_directory_problem,
)
from novafabric.cli._port import EXIT_PORT_IN_USE, address_in_use

if TYPE_CHECKING:
    import pydantic

    from novafabric.server.config import ServerConfig

server_app = typer.Typer(
    name="server",
    help="Manage the multi-user REST API server (Postgres + OIDC).",
    no_args_is_help=True,
)


def _admin_token(option: str | None) -> str | None:
    """``--token``, else ``NOVA_ADMIN_TOKEN``; None when neither is set."""
    if option:
        return check_header_token(option, "--token")
    return read_token_env("NOVA_ADMIN_TOKEN", header=True) or None


def _exit_on_invalid_config(exc: "pydantic.ValidationError") -> "typer.Exit":
    """Name each setting of the wrong type, never its value (it may be a secret); exit 2."""
    problems = "; ".join(
        f"{'.'.join(str(part) for part in error['loc']) or 'config'}: {error['msg']}"
        for error in exc.errors(include_url=False, include_context=False, include_input=False)
    )
    typer.echo(f"Invalid server config: {problems}", err=True)
    return typer.Exit(code=2)


def _exit_on_config_file_error(exc: Exception) -> "typer.Exit":
    """Print a ``ServerConfigFileError`` the same way for every command; exit 2.

    Returned (not raised) so callers write ``raise _exit_on_config_file_error(exc)
    from exc`` and keep the exception chain.
    """
    typer.echo(
        f"Error: {exc}. Fix that file or the --config path; without --config, "
        "~/.config/novafabric/server.yaml (optional) plus NOVAFABRIC_SERVER_* env are used.",
        err=True,
    )
    return typer.Exit(code=2)


_DB_PATH_HELP = "SQLite DB path. Default: the server config's db_path, else the registry default."
_CONFIG_PATH_HELP = (
    "Server YAML config (as for `nova server start`; default "
    "~/.config/novafabric/server.yaml). Its db_path names the registry when "
    "--db-path is not given."
)

_ConfigOption = Annotated[
    Optional[Path],  # noqa: UP007
    typer.Option("--config", "-c", help=_CONFIG_PATH_HELP),
]


#: ``create`` may make the file, ``change`` acts on rows in it, ``read`` only lists them.
_Access = Literal["create", "change", "read"]


def _announce_registry(path: Path, source: str, *, creates: bool) -> None:
    """Say on stderr which file a command acts on: the wrong one reads as success otherwise."""
    from novafabric._oneline import visible  # noqa: PLC0415

    # ``absolute`` only: the path is neither expanded nor resolved, as the server opens it.
    typer.echo(f"Registry: {visible(path.absolute())} (from {source})", err=True)
    if not os.path.exists(path):
        missing = " and will be created." if creates else " yet."
        typer.echo(f"note: this file does not exist{missing}", err=True)
    if str(path).startswith("~"):
        typer.echo(
            "warning: ~ is not expanded in this path: it names a folder called ~ in the "
            "current directory.",
            err=True,
        )
    elif not path.is_absolute():
        typer.echo(
            "warning: this path is relative to the current directory: a server started "
            "elsewhere reads another file.",
            err=True,
        )


def _use_registry(
    cfg: Optional["ServerConfig"],  # noqa: UP007
    db_path: Optional[Path],  # noqa: UP007
    config: Optional[Path],  # noqa: UP007
    *,
    access: _Access,
) -> Optional[Path]:  # noqa: UP007
    """Check and announce the registry: ``--db-path``, else the config's, else the default.

    Returns None for the default one. A configured file that is missing is refused
    (exit 2) unless the command creates it.
    """
    configured = cfg.db_path if cfg is not None and db_path is None else None
    if db_path is not None:
        path, source = db_path, "--db-path"
    elif configured:
        from novafabric.server.config import default_config_path  # noqa: PLC0415

        path = Path(configured)
        if os.environ.get("NOVAFABRIC_SERVER_DB_PATH"):
            source = "NOVAFABRIC_SERVER_DB_PATH"
        else:
            source = f"db_path in {(config or default_config_path()).absolute()}"
    else:
        path = _nf_paths.registry_db_path()
        source = "NOVAFABRIC_DB_PATH" if os.environ.get("NOVAFABRIC_DB_PATH") else "the default"
    require_local_path(path, "the registry database")  # before it is printed: a URL
    if configured:
        named_by = None if access == "create" else f"the database named by {source}"
        require_sqlite_database(path, named_by=named_by)
    elif access == "read" and db_path is not None:
        require_sqlite_database(db_path, named_by="--db-path")
    elif access == "read":
        require_sqlite_database(None)
    _announce_registry(path, source, creates=access != "read")
    return path if db_path is not None or configured else None


def _server_registry(
    db_path: Optional[Path], config: Optional[Path], *, access: _Access  # noqa: UP007
) -> Optional[Path]:  # noqa: UP007
    """The registry the server reads, so a command changes the file the server acts on."""
    if db_path is not None and config is None:
        # Nothing to look up; an unusable default config stays out of it.
        return _use_registry(None, db_path, None, access=access)
    import pydantic  # noqa: PLC0415

    from novafabric.server.config import ServerConfigFileError, load_config  # noqa: PLC0415

    try:
        cfg = load_config(config, strict=True)
    except ServerConfigFileError as exc:
        raise _exit_on_config_file_error(exc) from exc
    except pydantic.ValidationError as exc:
        raise _exit_on_invalid_config(exc) from exc
    except Exception as exc:  # noqa: BLE001 — its text can quote the file, secrets included
        from novafabric.server.config import default_config_path  # noqa: PLC0415

        named = (config or default_config_path()).absolute()
        typer.echo(
            f"Error: the server config {named} could not be read ({type(exc).__name__}). "
            "Fix it, or name the registry with --db-path and no --config.",
            err=True,
        )
        raise typer.Exit(code=2) from None
    return _use_registry(cfg, db_path, config, access=access)


@server_app.command("start")
def start_cmd(
    config: Annotated[
        Optional[Path],  # noqa: UP007
        typer.Option(
            "--config",
            "-c",
            help=(
                "Path to server YAML config file. A path given here must be a "
                "readable YAML mapping, or the command exits 2. Without it, "
                "~/.config/novafabric/server.yaml is read when present, else "
                "built-in defaults plus NOVAFABRIC_SERVER_* env."
            ),
            exists=False,
            file_okay=True,
            dir_okay=False,
        ),
    ] = None,
    backend: Annotated[
        Optional[str],  # noqa: UP007
        typer.Option(
            "--backend",
            help="Storage backend: 'sqlite' (default) or 'postgres'.",
        ),
    ] = None,
    host: Annotated[
        Optional[str],  # noqa: UP007
        typer.Option(
            "--host",
            help="Bind host (default from config or 127.0.0.1).",
        ),
    ] = None,
    port: Annotated[
        Optional[int],  # noqa: UP007
        typer.Option(
            "--port",
            "-p",
            min=0,
            max=65535,
            help="Bind port (default from config or 7433).",
        ),
    ] = None,
    insecure_no_auth: Annotated[
        bool,
        typer.Option(
            "--insecure-no-auth",
            help=(
                "INSECURE: disable local-token auth and treat every request "
                "as anonymous admin (pre-ADR-0184 behaviour). "
                "Env: NOVAFABRIC_SERVER_INSECURE_NO_AUTH."
            ),
        ),
    ] = False,
    i_know_this_is_public: Annotated[
        bool,
        typer.Option(
            "--i-know-this-is-public",
            help=(
                "Second confirmation required to combine --insecure-no-auth "
                "with a non-loopback --host (ADR-0184)."
            ),
        ),
    ] = False,
    i_accept_shared_capsule_store: Annotated[
        bool,
        typer.Option(
            "--i-accept-shared-capsule-store",
            help=(
                "Acknowledge that the capsule store is NOT tenant-partitioned "
                "and run more than one organization anyway (ADR-0178). "
                "Env: NOVAFABRIC_SERVER_I_ACCEPT_SHARED_CAPSULE_STORE."
            ),
        ),
    ] = False,
    workers: Annotated[
        int,
        typer.Option(
            "--workers",
            "-w",
            min=1,
            help=(
                "Number of uvicorn worker processes for horizontal scaling "
                "(default 1). >1 requires the postgres backend (multiple "
                "processes cannot safely share a SQLite file) and launches the "
                "app via an import-string factory so workers reconstruct config "
                "from the config file + NOVAFABRIC_SERVER_* env."
            ),
        ),
    ] = 1,
    log_format: Annotated[
        str,
        typer.Option(
            "--log-format",
            help=(
                "Server log format: 'text' (default) or 'json' for structured, "
                "machine-parseable logs carrying the request id. "
                "Env: NOVAFABRIC_SERVER_LOG_FORMAT."
            ),
        ),
    ] = "text",
) -> None:
    """Start the multi-user REST API server.

    With OIDC configured, requests authenticate with OIDC JWTs. Without OIDC
    (local mode, ADR-0184) the server requires an auto-generated local bearer
    token — printed at startup and stored at $NOVAFABRIC_HOME/.server-token
    (mode 0600); pin it via NOVAFABRIC_SERVER_TOKEN.

    The postgres backend needs NOVAFABRIC_POSTGRES_DSN; without it the command
    exits 2 and creates no database.

    Scope: run-time (long-running server process).

    \b
    Examples:
      nova server start
      nova server start --host 0.0.0.0 --port 8080
      nova server start --insecure-no-auth   # anonymous admin, loopback only
    """
    import logging

    try:
        import uvicorn
    except ImportError:
        typer.echo(
            "uvicorn is not installed. "
            "Run: pip install novafabric[server]",
            err=True,
        )
        raise typer.Exit(code=1)

    try:
        import pydantic

        from novafabric.server._protections import UnprotectedStartError, check_protections
        from novafabric.server.app import create_app
        from novafabric.server.config import (
            InsecureBindError,
            MissingPostgresDsnError,
            ServerConfigFileError,
            TlsConfigError,
            check_insecure_bind,
            check_postgres_dsn,
            check_tls_config,
            load_config,
        )
        from novafabric.server.observability import SELF_TRACE_TOKEN_ENV
    except ImportError as exc:
        typer.echo(
            f"Server module not available: {exc}. "
            "Run: pip install novafabric[server]",
            err=True,
        )
        raise typer.Exit(code=1)

    # Before the config, whose error would wrap this one in several lines.
    read_token_env("NOVAFABRIC_SERVER_TOKEN", header=True)
    read_token_env("NOVAFABRIC_SCIM_TOKEN")
    read_token_env(SELF_TRACE_TOKEN_ENV, header=True)

    try:
        # strict: an explicit --config that is missing or unreadable is an
        # error, never a silent start on built-in defaults.
        cfg = load_config(config, strict=True)
    except ServerConfigFileError as exc:
        raise _exit_on_config_file_error(exc) from exc
    except pydantic.ValidationError as exc:
        raise _exit_on_invalid_config(exc) from exc

    # CLI flags override config / env vars
    if backend is not None:
        cfg.backend = backend
    if host is not None:
        cfg.host = host
    if port is not None:
        cfg.port = port
    if insecure_no_auth:
        cfg.insecure_no_auth = True
    if i_know_this_is_public:
        cfg.i_know_this_is_public = True
    if i_accept_shared_capsule_store:
        cfg.i_accept_shared_capsule_store = True

    if (problem := _start_input_problem(cfg, log_format)) is not None:
        typer.echo(f"Refusing to start: {problem}", err=True)
        raise typer.Exit(code=2)

    # ADR-0184: re-check after CLI overrides (assignment skips model validation).
    try:
        check_insecure_bind(cfg)
        check_postgres_dsn(cfg)
        check_protections(cfg)
    except (InsecureBindError, MissingPostgresDsnError, UnprotectedStartError) as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=2)
    try:
        check_tls_config(cfg.tls)
    except TlsConfigError as exc:
        # Before the token file is written.
        typer.echo(f"Refusing to start: {exc}", err=True)
        raise typer.Exit(code=2) from None
    if address_in_use(cfg.host, cfg.port):
        typer.echo(
            f"Refusing to start: port {cfg.port} on {cfg.host} is already in use. Stop the "
            f"process that holds it (ss -ltnp 'sport = :{cfg.port}' shows it) or choose "
            "another port with --port.",
            err=True,
        )
        raise typer.Exit(code=EXIT_PORT_IN_USE)

    # Structured startup logging (uvicorn configures its own loggers later).
    # configure_logging honours --log-format / NOVAFABRIC_SERVER_LOG_FORMAT and
    # attaches the request-id filter so every record carries the correlation id.
    import os as _os

    from novafabric.server.request_id import LOG_FORMAT_ENV, configure_logging

    _os.environ[LOG_FORMAT_ENV] = log_format  # inherited by --workers processes
    configure_logging(log_format)
    log = logging.getLogger("novafabric.server")

    # OIDC-enabled deployments authenticate with OIDC JWTs; the local token
    # only exists in no-OIDC local mode (ADR-0184).
    if not cfg.oidc.enabled:
        if cfg.insecure_no_auth:
            log.warning(
                "INSECURE: --insecure-no-auth is set — every request is "
                "anonymous admin. Do not expose this server beyond loopback "
                "(bind host: %s). See ADR-0184.",
                cfg.host,
            )
        else:
            import sys as _sys

            from novafabric.server.local_token import (
                TOKEN_ENV,
                ensure_local_token,
                token_fingerprint,
            )

            try:
                token, token_path = ensure_local_token()
            except UnusableTokenError as exc:
                # Before --workers launches: no worker is started over it.
                typer.echo(f"Refusing to start: {exc}", err=True)
                raise typer.Exit(code=2) from None
            cfg.local_token = token
            # The secret is printed only when stderr is a terminal a human is
            # watching. Under nohup, systemd, Docker/Kubernetes, CI and every
            # other supervisor, stderr is a durable, routinely-collected file --
            # so the older "err channel is ephemeral" split protected nothing
            # (ADR-0263). Non-interactive starts get a non-reversible
            # fingerprint plus the path instead, which is enough to tell two
            # tokens apart without disclosing either.
            if _sys.stderr.isatty():
                typer.echo(
                    "Local auth token (OIDC disabled, ADR-0184): " + token,
                    err=True,
                )
            else:
                typer.echo(
                    "Local auth token (OIDC disabled, ADR-0184): "
                    f"fingerprint {token_fingerprint(token)}, not shown because "
                    "stderr is not a terminal. Read it from "
                    f"{token_path} (mode 0600), or pin one via {TOKEN_ENV}.",
                    err=True,
                )
            typer.echo(
                "Pass it on every request: Authorization: Bearer <token> "
                f"(e.g. curl -H 'Authorization: Bearer <token>' "
                f"http://{cfg.host}:{cfg.port}/v0/assets)",
                err=True,
            )
            # The logger records only the (non-secret) path and pinning hint.
            log.info(
                "Local auth token stored at %s (mode 0600); pin a stable token "
                "via %s.",
                token_path,
                TOKEN_ENV,
            )

    typer.echo(
        f"Starting NovaFabric server on {cfg.host}:{cfg.port} "
        f"[backend={cfg.backend}, workers={workers}]"
    )
    typer.echo("API docs: http://{}:{}/docs".format(cfg.host, cfg.port))
    typer.echo("Press Ctrl+C to stop.")

    if workers > 1:
        # The *metadata store* cannot be SQLite across writer processes; refuse
        # rather than corrupt it.
        #
        # B8: the old wording said "the SQLite backend cannot be shared safely
        # across worker processes", which reads as "postgres ⇒ no shared
        # SQLite". That is false. server/capsule_index.py writes the registry
        # index (`registry.db`) from every worker on every upload whatever
        # --backend says, so choosing postgres does not remove the shared SQLite
        # writer -- it unlocks the multi-worker mode that makes it shared. Say
        # what is actually being refused.
        if cfg.backend != "postgres":
            typer.echo(
                f"--workers {workers} requires --backend postgres: the SQLite "
                f"metadata store cannot be shared across writer processes. "
                f"(The registry index at registry.db is written by every worker "
                f"under either backend; it is opened with a busy timeout for "
                f"that reason.)",
                err=True,
            )
            raise typer.Exit(code=2)
        _launch_workers(uvicorn, cfg, config, workers)
    else:
        app = create_app(cfg)
        ssl_certfile, ssl_keyfile = _ssl_paths(cfg)
        uvicorn.run(
            app,
            host=cfg.host,
            port=cfg.port,
            # The length of a compressed answer can give away a secret in it.
            ws_per_message_deflate=False,
            ssl_certfile=ssl_certfile,
            ssl_keyfile=ssl_keyfile,
        )


def _libpq_can_read(dsn: str) -> bool:
    """Whether *dsn* parses; nothing is connected. True when psycopg is not installed."""
    try:
        from psycopg import Error  # noqa: PLC0415
        from psycopg.conninfo import conninfo_to_dict  # noqa: PLC0415
    except ImportError:
        return True
    try:
        conninfo_to_dict(dsn)
    except (Error, UnicodeError):
        return False
    return True


def _start_input_problem(cfg: "ServerConfig", log_format: str) -> Optional[str]:
    """Input the server used to start on, or fail on with a traceback."""
    if (host_problem := bind_host_problem(str(cfg.host))) is not None:
        return host_problem
    if cfg.backend not in ("sqlite", "postgres"):
        return f"unknown backend {cfg.backend!r}; choose 'sqlite' or 'postgres'."
    if log_format.lower() not in ("text", "json"):
        return f"unknown --log-format {log_format!r}; choose 'text' or 'json'."
    if cfg.backend == "postgres" and (dsn := (cfg.postgres_dsn or "").strip()):
        if not _libpq_can_read(dsn):
            # Not shown, nor is libpq's message: either may name the password.
            return "NOVAFABRIC_POSTGRES_DSN is not a connection string libpq can read."
    problem = sqlite_file_problem(
        Path(cfg.db_path) if cfg.db_path else _nf_paths.registry_db_path()
    )
    if problem is None:
        # It started, reported healthy, then listed nothing or answered 500.
        capsules = _nf_paths.default_capsule_dir()
        if (reason := unlistable_directory_problem(capsules)) is not None:
            problem = f"the capsule directory {capsules} cannot be listed ({reason})."
    return problem


#: uvicorn kills a worker that does not answer within this time, and starts another. The time
#: includes the start of the interpreter and the import of the app: with uvicorn's own 5 s, a
#: busy or CPU-limited host killed every worker before it was up, for ever.
_WORKER_ANSWER_SECONDS = 60


def _launch_workers(
    uvicorn: object, cfg: object, config_path: "Optional[Path]", workers: int
) -> None:
    """Launch the API under N uvicorn workers via the import-string factory.

    Worker processes cannot inherit the in-memory ``cfg``, so the resolved
    primitives (and any CLI-flag overrides) are exported as
    ``NOVAFABRIC_SERVER_*`` env vars; each worker's
    :func:`novafabric.server.factory.make_app` reloads an identical config.
    Secrets already travel via env only and are inherited untouched.
    """
    import os

    from novafabric.server.factory import CONFIG_ENV, FACTORY_TARGET

    # Export the effective config so workers reconstruct it faithfully.
    os.environ["NOVAFABRIC_SERVER_HOST"] = str(cfg.host)  # type: ignore[attr-defined]
    os.environ["NOVAFABRIC_SERVER_PORT"] = str(cfg.port)  # type: ignore[attr-defined]
    os.environ["NOVAFABRIC_SERVER_BACKEND"] = str(cfg.backend)  # type: ignore[attr-defined]
    if cfg.insecure_no_auth:  # type: ignore[attr-defined]
        os.environ["NOVAFABRIC_SERVER_INSECURE_NO_AUTH"] = "1"
    if cfg.i_know_this_is_public:  # type: ignore[attr-defined]
        os.environ["NOVAFABRIC_SERVER_I_KNOW_THIS_IS_PUBLIC"] = "1"
    if cfg.i_accept_shared_capsule_store:  # type: ignore[attr-defined]
        os.environ["NOVAFABRIC_SERVER_I_ACCEPT_SHARED_CAPSULE_STORE"] = "1"
    # L17: hand workers exactly the file the parent resolved. Without --config
    # the parent used the default path, so an inherited CONFIG_ENV (internal,
    # never user-facing) must be cleared -- otherwise every worker would load a
    # different file than the one the parent validated.
    if config_path is not None:
        os.environ[CONFIG_ENV] = str(config_path)
    else:
        os.environ.pop(CONFIG_ENV, None)

    uvicorn.run(  # type: ignore[attr-defined]
        FACTORY_TARGET,
        factory=True,
        host=cfg.host,  # type: ignore[attr-defined]
        port=cfg.port,  # type: ignore[attr-defined]
        workers=workers,
        ws_per_message_deflate=False,
        timeout_worker_healthcheck=_WORKER_ANSWER_SECONDS,
        ssl_certfile=_ssl_paths(cfg)[0],
        ssl_keyfile=_ssl_paths(cfg)[1],
    )


def _ssl_paths(cfg: object) -> "tuple[str | None, str | None]":
    """uvicorn ssl paths from the validated TLS block (ADR-0241).

    Validation is fail-closed at launch: unusable material refuses to start
    rather than silently serving plaintext.
    """
    from novafabric.server.config import check_tls_config

    tls = cfg.tls  # type: ignore[attr-defined]
    check_tls_config(tls)
    if not tls.enabled:
        return (None, None)
    return (tls.cert_path, tls.key_path)


# ---------------------------------------------------------------------------
# nova server issue-token
# ---------------------------------------------------------------------------


@server_app.command("issue-token")
def issue_token_cmd(
    subject: Annotated[
        str,
        typer.Option("--subject", help="Token subject (email or identifier)."),
    ],
    roles: Annotated[
        str,
        typer.Option(
            "--roles",
            help="Comma-separated list of roles (e.g. reader,writer).",
        ),
    ] = "reader",
    expires_in: Annotated[
        str,
        typer.Option(
            "--expires-in",
            help="Token lifetime (e.g. 90d, 30d). Default: 90d.",
        ),
    ] = "90d",
    key_path: Annotated[
        Optional[Path],  # noqa: UP007
        typer.Option(
            "--key-path",
            help=(
                "Path to the ed25519 private key PEM, or its .pub sibling "
                "(the private key next to it is used). "
                "Defaults to NOVAFABRIC_OFFLINE_KEY_PATH env var, "
                "or $NOVAFABRIC_HOME/keys/offline-key.pem."
            ),
            exists=False,
        ),
    ] = None,
) -> None:
    """Issue a signed offline JWT for airgapped or Slurm use.

    Generates an Ed25519 keypair if one does not already exist at --key-path.
    Prints the signed token to stdout.

    Scope: single server.

    \b
    Examples:
      nova server issue-token --subject alice@example.com
      nova server issue-token --subject worker-01 --roles reader,writer --expires-in 30d
    """
    from novafabric.server.offline_tokens import names_public_key_only, signing_key_path

    require_text(subject, "--subject")
    require_text(roles, "--roles")
    named_key = _resolve_key_path(key_path)
    role_list = [r.strip() for r in roles.split(",") if r.strip()]
    if not role_list:
        typer.echo("error: --roles names no role.", err=True)
        raise typer.Exit(code=2)
    days = _parse_days(expires_in)
    # L22: NOVAFABRIC_OFFLINE_KEY_PATH may name the keypair's .pub file (what the
    # server needs). Sign with its private sibling; never generate a new keypair
    # over a public key that servers already trust.
    if names_public_key_only(named_key):
        typer.echo(
            f"Error: {named_key} is a public key and there is no private key next to "
            f"it ({signing_key_path(named_key)}). Issue tokens on the host that holds "
            "the private signing key, or pass --key-path <private-key.pem>.",
            err=True,
        )
        raise typer.Exit(code=2)
    resolved_key = signing_key_path(named_key)

    try:
        from novafabric.server.offline_tokens import (
            OfflineKeyError,
            generate_keypair,
            issue_token,
        )

        if not resolved_key.exists():
            # L3: status lines go to stderr -- `TOKEN=$(nova server issue-token ...)`
            # captures stdout, which must hold the token and nothing else.
            typer.echo(f"Key not found at {resolved_key}. Generating new keypair …", err=True)
            generate_keypair(resolved_key)
            typer.echo(
                f"Keypair written to {resolved_key} / {resolved_key.with_suffix('.pub')}",
                err=True,
            )

        token = issue_token(
            subject=subject,
            roles=role_list,
            expires_in_days=days,
            key_path=resolved_key,
        )
    except ImportError as exc:
        # PyJWT lives in the `server` extra (ADR-0222 OQ-2). Its message already
        # names the extra — pass it through instead of burying it under a
        # generic "Failed to issue token".
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1)
    except OfflineKeyError as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(code=2)
    except Exception as exc:  # noqa: BLE001
        typer.echo(f"Failed to issue token: {exc}", err=True)
        raise typer.Exit(code=1)

    # B6a: the server ignores offline tokens entirely unless it was started
    # with NOVAFABRIC_OFFLINE_KEY_PATH. Nothing else told the operator that, so
    # a correctly-minted token came back 401 "Invalid local token" and the
    # documented multi-node path cost a debugging session.
    #
    # Printed on stderr, and BEFORE the token, for two reasons that must both
    # hold: `TOK=$(nova server issue-token ...)` captures stdout only, and the
    # token stays the LAST line of the combined stream -- which is the contract
    # tests/test_server_cli_commands.py relies on to extract it.
    typer.echo(
        f"The server accepts this token only if it was started with\n"
        f"  NOVAFABRIC_OFFLINE_KEY_PATH={resolved_key.with_suffix('.pub')}\n"
        f"(the public key is enough to verify; either file of the pair works here and "
        f"for issue-token). Without it, offline-JWT authentication is disabled and "
        f"this token is rejected. See ADR-0018.",
        err=True,
    )
    typer.echo(token)


# ---------------------------------------------------------------------------
# nova server revoke-token
# ---------------------------------------------------------------------------


#: Mirrors the admin route's path pattern (server/routes/admin.py), so a token id
#: the server would answer 422 is a usage error here (exit 2), not "server refused".
_REVOKE_TOKEN_ID_RE = r"^[A-Za-z0-9._:-]{1,128}$"


@server_app.command("revoke-token")
def revoke_token_cmd(
    token_id: Annotated[str, typer.Argument(help="Token ID (jti) to revoke.")],
    key_path: Annotated[
        Optional[Path],  # noqa: UP007
        typer.Option(
            "--key-path",
            help="Either file of the ed25519 keypair (local mode only).",
            exists=False,
        ),
    ] = None,
    server: Annotated[
        Optional[str],  # noqa: UP007
        typer.Option(
            "--server",
            help=(
                "Server URL. Records the revocation in that server's registry "
                "(POST /v0/admin/offline-tokens/{jti}/revoke) instead of the "
                "local token store. Needs an admin bearer token."
            ),
        ),
    ] = None,
    token: Annotated[
        Optional[str],  # noqa: UP007
        typer.Option(
            "--token",
            help=(
                "Admin bearer token for --server (default: NOVA_ADMIN_TOKEN, "
                "then the stored `nova login` credentials)."
            ),
        ),
    ] = None,
    reason: Annotated[
        Optional[str],  # noqa: UP007
        typer.Option("--reason", help="Reason recorded with the revocation (--server only)."),
    ] = None,
) -> None:
    """Revoke an offline token by its token ID.

    With --server URL, records the revocation in that server's registry
    through POST /v0/admin/offline-tokens/{jti}/revoke (admin role). Every
    offline-token request to that server checks the registry, so the token
    stops working there on the next call, even when the server holds only the
    .pub. Revoking an already-revoked token succeeds. Run it once per server
    that accepts the token.

    Without --server, marks the token as revoked in the local token store
    that issue-token wrote: <key-stem>-tokens.db, next to the key that
    --key-path (or NOVAFABRIC_OFFLINE_KEY_PATH) names. A server refuses the
    token only if it reads that same file: its NOVAFABRIC_OFFLINE_KEY_PATH
    must sit in the same directory, with the same stem, on the same
    filesystem. A server on another host that holds only the .pub never sees
    this revocation and keeps accepting the token until it expires; use
    --server for that server.

    The token ID (jti) is in the JWT payload.

    Exit codes: 0 revoked (or already revoked); 1 the server or store refused
    or could not be reached; 2 usage error.

    Scope: one server's registry (--server), else the issuing host's token
    store.

    \b
    Examples:
      nova server revoke-token <token-jti>
      nova server revoke-token <token-jti> --server https://nova.example.com --token $ADMIN_TOKEN
    """
    if server is None:
        if token is not None or reason is not None:
            typer.echo("Error: --token and --reason need --server.", err=True)
            raise typer.Exit(code=2)
    else:
        if key_path is not None:
            typer.echo(
                "Error: --key-path selects the local token store; it cannot be "
                "combined with --server.",
                err=True,
            )
            raise typer.Exit(code=2)
        _revoke_token_on_server(token_id, server=server, token=token, reason=reason)
        return

    resolved_key = _resolve_key_path(key_path)

    try:
        from novafabric.server.offline_tokens import revoke_token

        revoke_token(token_id, resolved_key)
    except (KeyError, ImportError) as exc:
        # ImportError: PyJWT lives in the `server` extra (ADR-0222 OQ-2) and its
        # message already names it. Both cases carry a usable message already.
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1)
    except Exception as exc:  # noqa: BLE001
        typer.echo(f"Failed to revoke token: {exc}", err=True)
        raise typer.Exit(code=1)

    typer.echo(f"Token '{token_id}' revoked.")


def _revoke_token_on_server(
    token_id: str, *, server: str, token: str | None, reason: str | None
) -> None:
    """POST the revocation to *server*'s admin route; exit 0, 1 or 2.

    Fails closed: only a 200 whose JSON says ``"revoked": true`` counts as
    revoked. Anything else (an HTTP error, a non-JSON body, a proxy's 200 page)
    exits 1, so a script never reads an unconfirmed revocation as done.
    """
    import re
    from urllib.parse import quote

    import httpx

    from novafabric._oneline import one_line
    from novafabric.proxy._url import redacted_url

    if not re.fullmatch(_REVOKE_TOKEN_ID_RE, token_id):
        typer.echo(
            "Error: a token ID is 1-128 characters from A-Z a-z 0-9 . _ : - "
            "(the jti claim of the JWT).",
            err=True,
        )
        raise typer.Exit(code=2)
    if reason is not None and len(reason) > 1024:
        typer.echo("Error: --reason is limited to 1024 characters.", err=True)
        raise typer.Exit(code=2)
    server_url = server.rstrip("/")
    if not server_url.startswith(("http://", "https://")):
        typer.echo("Error: --server must be an http:// or https:// URL.", err=True)
        raise typer.Exit(code=2)

    shown = redacted_url(server_url)  # it may hold a password

    bearer: str | None = _admin_token(token)
    if not bearer:
        try:
            from novafabric.cli.login import get_token

            bearer = get_token(server_url)
        except Exception:  # noqa: BLE001
            bearer = None
    headers: dict[str, str] = {}
    if bearer:
        from novafabric.cli.server_read import _warn_if_unencrypted

        _warn_if_unencrypted(server_url)
        headers["Authorization"] = f"Bearer {bearer}"

    url = f"{server_url}/v0/admin/offline-tokens/{quote(token_id, safe='')}/revoke"
    try:
        resp = httpx.post(url, headers=headers, json={"reason": reason}, timeout=15)
    except (httpx.InvalidURL, UnicodeError):
        # Its text can quote a part of a password in the URL.
        typer.echo("Error: --server is not a valid URL.", err=True)
        raise typer.Exit(code=2) from None
    except httpx.HTTPError as exc:
        typer.echo(f"Could not reach {shown}: {exc}", err=True)
        raise typer.Exit(code=1) from None

    if resp.status_code != 200:
        hint = ""
        if resp.status_code in (401, 403):
            hint = (
                " The route needs an admin bearer token "
                "(--token, NOVA_ADMIN_TOKEN, or nova login)."
            )
        elif resp.status_code == 404:
            hint = " This server may predate offline-token revocation."
        typer.echo(
            f"Server refused the revocation: HTTP {resp.status_code}: "
            f"{one_line(resp.text, 500)}{hint}",
            err=True,
        )
        raise typer.Exit(code=1)

    try:
        data = resp.json()
    except ValueError:
        data = None
    if not isinstance(data, dict) or data.get("revoked") is not True:
        typer.echo(
            "Server answered HTTP 200 without confirming the revocation: "
            f"{one_line(resp.text, 500)}",
            err=True,
        )
        raise typer.Exit(code=1)

    if data.get("already_revoked") is True:
        since = data.get("revoked_at")
        suffix = f" (since {one_line(since)})" if isinstance(since, str) and since else ""
        typer.echo(f"Token '{token_id}' was already revoked on {shown}{suffix}.")
    else:
        typer.echo(f"Token '{token_id}' revoked on {shown}.")


# ---------------------------------------------------------------------------
# nova server assign-role
# ---------------------------------------------------------------------------


@server_app.command("assign-role")
def assign_role_cmd(
    user: Annotated[str, typer.Argument(help="Subject (email or identifier).")],
    role: Annotated[str, typer.Argument(help="Role to assign: reader, writer, admin, auditor.")],
    assigned_by: Annotated[
        str,
        typer.Option("--assigned-by", help="Who is making the assignment."),
    ] = "cli",
    db_path: Annotated[
        Optional[Path],  # noqa: UP007
        typer.Option("--db-path", help=_DB_PATH_HELP),
    ] = None,
    config: _ConfigOption = None,
) -> None:
    """Record a role for a user (reader, writer, admin, or auditor).

    Scope: single server.

    The row takes effect only once the workspace/org model is in use (a scoped
    membership or service account exists, ADR-0178); until then a principal's
    roles come from its token, and the command says so on stderr.

    \b
    Examples:
      nova server assign-role alice@example.com reader
      nova server assign-role ci-bot writer --assigned-by admin@example.com
    """
    require_local_path(db_path, "--db-path")
    require_text(user, "USER")
    valid_roles = {"reader", "writer", "admin", "auditor"}
    if role not in valid_roles:
        roles_str = ", ".join(sorted(valid_roles))
        typer.echo(f"Invalid role '{role}'. Choose from: {roles_str}", err=True)
        raise typer.Exit(code=1)

    db_path = _server_registry(db_path, config, access="create")
    # Imported before the write: it needs the server extra, and a missing extra
    # must refuse the command, not fail it after the row is stored.
    from novafabric.server.rbac import NOT_IN_FORCE_EXPLANATION, role_assignments_in_force

    try:
        from novafabric.server.rbac_store import assign_role

        assign_role(user, role, assigned_by, db_path=db_path)
    except Exception as exc:  # noqa: BLE001
        typer.echo(f"Failed to assign role: {exc}", err=True)
        raise typer.Exit(code=1)

    if role_assignments_in_force(db_path=db_path):
        typer.echo(f"Role '{role}' assigned to '{user}'.")
        return
    # H6: the row is written (the ADR-0060 last-admin guard counts it, and it
    # takes effect the moment the workspace/org model is in use), but it grants
    # nothing today — never print "assigned" for an assignment with no effect.
    typer.echo(f"Role '{role}' recorded for '{user}' in role_assignments.")
    typer.echo(
        f"warning: this assignment is not in force: {NOT_IN_FORCE_EXPLANATION}", err=True
    )


# ---------------------------------------------------------------------------
# nova server list-scim-events
# ---------------------------------------------------------------------------


@server_app.command("list-scim-events")
def list_scim_events_cmd(
    subject: Annotated[
        Optional[str],  # noqa: UP007
        typer.Option("--subject", help="Filter the trail to one subject (userName)."),
    ] = None,
    as_json: Annotated[
        bool,
        typer.Option("--json", help="Emit the events as a JSON array for tooling."),
    ] = False,
    db_path: Annotated[
        Optional[Path],  # noqa: UP007
        typer.Option("--db-path", help=_DB_PATH_HELP),
    ] = None,
    config: _ConfigOption = None,
) -> None:
    """List the append-only SCIM provisioning audit trail (ADR-0139 D5).

    Read-only. For auditors reviewing who was provisioned or deprovisioned, when,
    and every group→role remap. Scope: single server.

    \b
    Examples:
      nova server list-scim-events
      nova server list-scim-events --subject alice@example.com
      nova server list-scim-events --json
    """
    from novafabric.server.scim_store import list_audit_events

    db_path = _server_registry(db_path, config, access="read")
    events = list_audit_events(subject=subject, db_path=db_path)

    if as_json:
        import json

        typer.echo(json.dumps(events, indent=2, default=str))
        return

    if not events:
        typer.echo("No SCIM provisioning events recorded.")
        return

    from rich.console import Console
    from rich.table import Table

    table = Table(title="SCIM provisioning audit trail")
    table.add_column("occurred_at", style="cyan", no_wrap=True)
    table.add_column("operation")
    table.add_column("type")
    table.add_column("subject", style="bold")
    table.add_column("roles: before → after")
    for ev in events:
        before = ", ".join(ev["roles_before"]) or "—"
        after = ", ".join(ev["roles_after"]) or "—"
        # The subject and role names come from the identity provider: not markup.
        table.add_row(
            safe(ev["occurred_at"]),
            safe(ev["operation"]),
            safe(ev["resource_type"]),
            safe(ev["subject"]),
            safe(f"{before} → {after}"),
        )
    # Wide, non-terminal console so long values are not truncated in pipes.
    Console(emoji=False, width=200).print(table)


# ---------------------------------------------------------------------------
# nova server scim-map-group
# ---------------------------------------------------------------------------


@server_app.command("scim-map-group")
def scim_map_group_cmd(
    group: Annotated[
        Optional[str],  # noqa: UP007
        typer.Argument(help="IdP group displayName (omit with --list)."),
    ] = None,
    role: Annotated[
        Optional[str],  # noqa: UP007
        typer.Argument(
            help="RBAC role: reader, writer, admin, auditor, promoter, approver."
        ),
    ] = None,
    remove: Annotated[
        bool,
        typer.Option("--remove", help="Remove the mapping for <group> instead of setting it."),
    ] = False,
    list_mappings: Annotated[
        bool,
        typer.Option(
            "--list",
            help="Print the effective group→role map (config + env overrides) and exit.",
        ),
    ] = False,
    config: Annotated[
        Optional[Path],  # noqa: UP007
        typer.Option(
            "--config",
            parser=non_empty_path,
            metavar="PATH",
            help="Server YAML config path. Defaults to ~/.config/novafabric/server.yaml.",
        ),
    ] = None,
) -> None:
    """Declare, --remove, or --list IdP-group → RBAC-role mappings in the server config.

    ADR-0139 D3: SCIM Groups map to RBAC roles via this operator-declared config
    (`scim.group_role_map`, ADR-0029). Membership then grants/revokes the role
    through the /scim/v2/Groups routes. --list reads the effective loaded config;
    add/remove edit the YAML in place (a running server picks the change up on
    restart). Scope: single server.

    \b
    Examples:
      nova server scim-map-group Engineering writer
      nova server scim-map-group SRE-Admins admin
      nova server scim-map-group Engineering --remove
      nova server scim-map-group --list
    """
    import pydantic  # noqa: PLC0415
    import yaml

    from novafabric import _bounded_read, _bounded_yaml  # noqa: PLC0415
    from novafabric.server.config import (
        ServerConfigFileError,
        default_config_path,
        load_config,
    )
    from novafabric.server.scim_group_mapping import VALID_SCIM_ROLES

    if list_mappings:
        # --list reads the config: a named file that is missing is an error, not
        # an empty map. (Setting/removing a mapping creates the file instead.)
        try:
            current = load_config(config, strict=True).scim.group_role_map
        except ServerConfigFileError as exc:
            raise _exit_on_config_file_error(exc) from exc
        except pydantic.ValidationError as exc:
            raise _exit_on_invalid_config(exc) from exc
        if not current:
            typer.echo("No group→role mappings configured.")
            return
        width = max(len(g) for g in current)
        for name in sorted(current):
            typer.echo(f"{name.ljust(width)}  ->  {current[name]}")
        return

    if group is None:
        typer.echo("A group displayName is required unless --list is given.", err=True)
        raise typer.Exit(code=1)
    if not remove:
        # --remove takes any name: an earlier version could write an empty one.
        require_text(group, "GROUP")
        if role is None:
            typer.echo("A role is required unless --remove or --list is given.", err=True)
            raise typer.Exit(code=1)
        if role not in VALID_SCIM_ROLES:
            roles_str = ", ".join(sorted(VALID_SCIM_ROLES))
            typer.echo(f"Invalid role '{role}'. Choose from: {roles_str}", err=True)
            raise typer.Exit(code=1)

    path = config or default_config_path()
    if path.is_dir():  # "." has no name to put the lock file beside
        typer.echo(f"error: --config is a directory: {path}", err=True)
        raise typer.Exit(code=2)
    path.parent.mkdir(parents=True, exist_ok=True)
    with _config_edit_lock(path):
        try:
            text = _bounded_read.read_regular_text(path) if path.exists() else None
        except OSError as exc:
            typer.echo(
                f"Error: server config {path} is not readable ({exc.strerror}). "
                "Nothing was changed.",
                err=True,
            )
            raise typer.Exit(code=2) from None
        loaded = None if text is None else _bounded_yaml.safe_load(text)
        # The file is written back whole, so a block of another type is never replaced.
        raw = _config_mapping(loaded, path, "the file")
        scim = _config_mapping(raw.get("scim"), path, "scim")
        raw["scim"] = scim
        mapping = _config_mapping(scim.get("group_role_map"), path, "scim.group_role_map")
        scim["group_role_map"] = mapping

        if remove:
            existed = mapping.pop(group, None) is not None
            msg = (
                f"Removed group→role mapping for '{group}'."
                if existed
                else f"No mapping existed for group '{group}'."
            )
        else:
            mapping[group] = role
            msg = f"Mapped group '{group}' → role '{role}'."

        # Resolved, so a linked config keeps its link and the target is replaced.
        target = path.resolve()
        atomic_write_bytes(
            target,
            yaml.safe_dump(raw, sort_keys=False).encode("utf-8"),
            mode=stat.S_IMODE(target.stat().st_mode) if target.exists() else None,
        )
    typer.echo(msg)


def _config_mapping(value: object, path: Path, what: str) -> dict[str, object]:
    """*value* as a block of the server config, empty when absent; else exit 2."""
    if value is None:
        return {}
    if isinstance(value, dict):
        return value
    typer.echo(
        f"Error: server config {path}: {what} must be a YAML mapping, not "
        f"{type(value).__name__}. Nothing was changed.",
        err=True,
    )
    raise typer.Exit(code=2)


@contextmanager
def _config_edit_lock(path: Path) -> Iterator[None]:
    """One editor of the server config at a time (``<config>.lock``).

    Where ``flock`` is unavailable or refused, the edit runs unlocked.
    """
    try:
        import fcntl  # noqa: PLC0415
    except ImportError:  # pragma: no cover - POSIX only
        yield
        return
    with open(path.with_name(path.name + ".lock"), "ab") as lock:
        with contextlib.suppress(OSError):
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        yield


# ---------------------------------------------------------------------------
# nova server revoke-role
# ---------------------------------------------------------------------------


@server_app.command("revoke-role")
def revoke_role_cmd(
    user: Annotated[str, typer.Argument(help="Subject (email or identifier).")],
    role: Annotated[str, typer.Argument(help="Role to revoke: reader, writer, admin, auditor.")],
    db_path: Annotated[
        Optional[Path],  # noqa: UP007
        typer.Option("--db-path", help=_DB_PATH_HELP),
    ] = None,
    config: Annotated[
        Optional[Path],  # noqa: UP007
        typer.Option(
            "--config",
            "-c",
            help=(
                "Server YAML config (as for `nova server start`; default "
                "~/.config/novafabric/server.yaml). Its db_path names the registry "
                "when --db-path is not given, and its `oidc:` block decides whether "
                "revoking the last admin row is a lockout."
            ),
        ),
    ] = None,
) -> None:
    """Revoke a user's role on the NovaFabric server.

    The last admin cannot be removed (lockout invariant enforced) unless the
    server config has OIDC configured, so JWT-claim admins can still log in
    (ADR-0060).

    Scope: single server.

    \b
    Examples:
      nova server revoke-role alice@example.com admin
      nova server revoke-role alice@example.com admin --config /etc/nova/server.yaml
    """
    require_local_path(db_path, "--db-path")
    require_utf8(user, "USER")
    try:
        from novafabric.server.config import ServerConfigFileError, load_config
        from novafabric.server.rbac_store import LastAdminError, revoke_role
    except ImportError as exc:
        typer.echo(f"Failed to revoke role: {exc}", err=True)
        raise typer.Exit(code=1) from exc

    # L15: the guard's OIDC input is the server's own config (YAML oidc:),
    # never an env var the server does not read. A bad --config is exit 2,
    # like start -- not the generic exit 1 below.
    try:
        cfg = load_config(config, strict=True)
    except ServerConfigFileError as exc:
        raise _exit_on_config_file_error(exc) from exc
    except Exception as exc:  # noqa: BLE001 — e.g. invalid keys; unchanged exit 1
        typer.echo(f"Failed to revoke role: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    db_path = _use_registry(cfg, db_path, config, access="change")

    try:
        deleted = revoke_role(user, role, db_path=db_path, oidc_configured=cfg.oidc.enabled)
    except LastAdminError as exc:
        typer.echo(f"Refused: {exc}", err=True)
        raise typer.Exit(code=2) from exc
    except Exception as exc:  # noqa: BLE001
        typer.echo(f"Failed to revoke role: {exc}", err=True)
        raise typer.Exit(code=1)

    if not deleted:
        typer.echo(f"No assignment of role '{role}' to '{user}' was found.", err=True)
        raise typer.Exit(code=1)
    typer.echo(f"Role '{role}' revoked from '{user}'.")


# ---------------------------------------------------------------------------
# nova server flush-jwks-cache
# ---------------------------------------------------------------------------


@server_app.command("flush-jwks-cache")
def flush_jwks_cache_cmd(
    server: Annotated[
        str,
        typer.Option("--server", help="Server URL."),
    ] = "http://localhost:7433",
    token: Annotated[
        Optional[str],  # noqa: UP007
        typer.Option("--token", help="Bearer token with admin role."),
    ] = None,
) -> None:
    """Force the running server to re-fetch its JWKS from the OIDC provider.

    Useful after rotating OIDC signing keys. Requires an admin bearer token.

    Scope: single running server.

    \b
    Examples:
      nova server flush-jwks-cache
      nova server flush-jwks-cache --server https://nova.example.com --token $ADMIN_TOKEN
    """
    require_text(server, "--server")
    import httpx

    server_url = server.rstrip("/")
    bearer: str | None = _admin_token(token)

    if not bearer:
        # Try stored credentials
        try:
            from novafabric.cli.login import get_token

            bearer = get_token(server_url)
        except Exception:  # noqa: BLE001
            pass

    headers: dict[str, str] = {}
    if bearer:
        from novafabric.cli.server_read import _warn_if_unencrypted

        _warn_if_unencrypted(server_url)
        headers["Authorization"] = f"Bearer {bearer}"

    try:
        resp = httpx.post(f"{server_url}/v0/admin/flush-jwks", headers=headers, timeout=15)
        resp.raise_for_status()
        data = resp.json()
        typer.echo(data.get("message", "JWKS cache flushed."))
    except httpx.HTTPStatusError as exc:
        typer.echo(f"HTTP {exc.response.status_code}: {exc.response.text}", err=True)
        raise typer.Exit(code=1)
    except Exception as exc:  # noqa: BLE001
        typer.echo(f"Failed: {exc}", err=True)
        raise typer.Exit(code=1)


# ---------------------------------------------------------------------------
# nova server saml-metadata
# ---------------------------------------------------------------------------


@server_app.command("saml-metadata")
def saml_metadata_cmd(
    config: Annotated[
        Optional[Path],  # noqa: UP007
        typer.Option(
            "--config",
            "-c",
            help=(
                "Path to server YAML config file. "
                "Defaults to ~/.config/novafabric/server.yaml."
            ),
            exists=False,
            file_okay=True,
            dir_okay=False,
        ),
    ] = None,
) -> None:
    """Emit this SP's SAML metadata XML for IdP registration (ADR-0138).

    Read-only, no side effects. Requires a ``saml:`` block in the server
    config with ``enabled: true``. Prints the metadata XML to stdout so the
    IdP administrator can register NovaFabric as a Service Provider.

    Experimental (ADR-0138 partial slice): SP metadata and config work today;
    live assertion consumption is pending the D5 library license gate.

    Scope: single server.

    \b
    Examples:
      nova server saml-metadata
      nova server saml-metadata --config /etc/novafabric/server.yaml > sp-metadata.xml
    """
    try:
        import pydantic  # noqa: PLC0415

        from novafabric.server.config import ServerConfigFileError, load_config
        from novafabric.server.saml import render_sp_metadata
    except ImportError as exc:
        typer.echo(
            f"Server module not available: {exc}. Run: pip install novafabric[server]",
            err=True,
        )
        raise typer.Exit(code=1)

    try:
        cfg = load_config(config, strict=True)
    except ServerConfigFileError as exc:
        raise _exit_on_config_file_error(exc) from exc
    except pydantic.ValidationError as exc:
        raise _exit_on_invalid_config(exc) from exc
    if cfg.saml is None or not cfg.saml.enabled:
        typer.echo(
            "SAML is not configured: add a `saml:` block with `enabled: true` "
            "to the server config (see docs/operator-guide.md, ADR-0138).",
            err=True,
        )
        raise typer.Exit(code=1)

    typer.echo(render_sp_metadata(cfg.saml), nl=False)


# ---------------------------------------------------------------------------
# nova server api-key create|list|revoke|rotate (ADR-0193 Track 1, experimental)
# ---------------------------------------------------------------------------

api_key_app = typer.Typer(
    name="api-key",
    help=(
        "Manage first-class API keys (experimental, ADR-0193). "
        "Keys are hashed at rest and shown exactly once at creation."
    ),
    no_args_is_help=True,
)
server_app.add_typer(api_key_app)

# `nova server usage reconcile|export` (ADR-0208 P2, experimental) lives in its
# own module; registered here so the group sits under `nova server`.
from novafabric.cli.server_usage import usage_app  # noqa: E402

server_app.add_typer(usage_app)

# Read-only `nova server workspace|service-account|webhook` over HTTP (experimental).
from novafabric.cli.server_read import (  # noqa: E402
    service_account_app,
    webhook_app,
    workspace_app,
)

server_app.add_typer(workspace_app)
server_app.add_typer(service_account_app)
server_app.add_typer(webhook_app)


@api_key_app.command("create")
def api_key_create_cmd(
    owner: Annotated[
        str,
        typer.Option("--owner", help="Owning principal (user or svc:<name>)."),
    ],
    roles: Annotated[
        str,
        typer.Option(
            "--roles",
            help="Comma-separated roles: reader, writer, admin, auditor.",
        ),
    ] = "reader",
    workspace: Annotated[
        Optional[str],  # noqa: UP007
        typer.Option("--workspace", help="Optional workspace scope (ADR-0178)."),
    ] = None,
    expires_in: Annotated[
        Optional[str],  # noqa: UP007
        typer.Option(
            "--expires-in",
            help="Optional key lifetime (e.g. 90d). Default: no expiry.",
        ),
    ] = None,
    created_by: Annotated[
        str,
        typer.Option("--created-by", help="Actor recorded in the audit log."),
    ] = "cli",
    db_path: Annotated[
        Optional[Path],  # noqa: UP007
        typer.Option("--db-path", help=_DB_PATH_HELP),
    ] = None,
    config: _ConfigOption = None,
) -> None:
    """Create an API key and print it ONCE (experimental, ADR-0193).

    Only the sha256 of the secret is stored; the full key cannot be
    recovered later. The creation is appended to the hash-chained audit log.

    Scope: single server.

    \b
    Examples:
      nova server api-key create --owner alice@example.com --roles reader
      nova server api-key create --owner svc:ci-bot --roles reader,writer --expires-in 90d
    """
    require_local_path(db_path, "--db-path")
    require_text(owner, "--owner")
    db_path = _server_registry(db_path, config, access="create")
    from novafabric.server.api_keys import BlankWorkspaceError, InvalidRoleError, create_key

    role_list = [r.strip() for r in roles.split(",") if r.strip()]
    days = _parse_days(expires_in) if expires_in else None

    try:
        key, record = create_key(
            owner,
            role_list,
            actor=created_by,
            workspace=workspace,
            expires_in_days=days,
            db_path=db_path,
        )
    except (InvalidRoleError, BlankWorkspaceError) as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1)
    except Exception as exc:  # noqa: BLE001
        typer.echo(f"Failed to create API key: {exc}", err=True)
        raise typer.Exit(code=1)

    typer.echo(f"API key created (key_id: {record['key_id']}).")
    typer.echo(
        "This key is shown once and cannot be recovered — store it now:"
    )
    typer.echo(key)


@api_key_app.command("list")
def api_key_list_cmd(
    as_json: Annotated[
        bool,
        typer.Option("--json", help="Emit the keys as a JSON array for tooling."),
    ] = False,
    db_path: Annotated[
        Optional[Path],  # noqa: UP007
        typer.Option("--db-path", help=_DB_PATH_HELP),
    ] = None,
    config: _ConfigOption = None,
) -> None:
    """List API keys — metadata only, never secrets or hashes (ADR-0193).

    Scope: single server.

    \b
    Examples:
      nova server api-key list
      nova server api-key list --json
    """
    from novafabric.server.api_keys import list_keys

    db_path = _server_registry(db_path, config, access="read")
    keys = list_keys(db_path=db_path)

    if as_json:
        import json

        typer.echo(json.dumps(keys, indent=2, default=str))
        return

    if not keys:
        typer.echo("No API keys found.")
        return

    from rich.console import Console
    from rich.table import Table

    table = Table(title="API keys (secrets are never stored or shown)")
    table.add_column("key_id", style="bold", no_wrap=True)
    table.add_column("owner")
    table.add_column("roles")
    table.add_column("workspace")
    table.add_column("created_at", style="cyan", no_wrap=True)
    table.add_column("expires_at")
    table.add_column("status")
    for row in keys:
        status = "revoked" if row["revoked_at"] else "active"
        table.add_row(
            safe(row["key_id"]),
            safe(row["owner"]),
            safe(", ".join(row["roles"])),
            safe(_workspace_cell(row["workspace"])),
            safe(row["created_at"]),
            safe(row["expires_at"] or "—"),
            status,
        )
    # Wide, non-terminal console so long values are not truncated in pipes.
    Console(emoji=False, width=200).print(table)


@api_key_app.command("revoke")
def api_key_revoke_cmd(
    key_id: Annotated[
        str,
        typer.Argument(
            help="Public key_id to revoke. An id that starts with - goes last, after --."
        ),
    ],
    revoked_by: Annotated[
        str,
        typer.Option("--revoked-by", help="Actor recorded in the audit log."),
    ] = "cli",
    db_path: Annotated[
        Optional[Path],  # noqa: UP007
        typer.Option("--db-path", help=_DB_PATH_HELP),
    ] = None,
    config: _ConfigOption = None,
) -> None:
    """Revoke an API key by key_id — effective immediately (ADR-0193).

    Verification is a DB lookup, so the key is rejected on the very next
    request. The revocation is appended to the hash-chained audit log.

    Scope: single server.

    \b
    Examples:
      nova server api-key revoke a1b2c3d4
    """
    require_local_path(db_path, "--db-path")
    require_utf8(key_id, "KEY_ID")
    db_path = _server_registry(db_path, config, access="change")
    from novafabric.server.api_keys import UnknownKeyError, revoke_key

    try:
        revoke_key(key_id, actor=revoked_by, db_path=db_path)
    except UnknownKeyError as exc:
        typer.echo(str(exc.args[0]) if exc.args else str(exc), err=True)
        raise typer.Exit(code=1)
    except Exception as exc:  # noqa: BLE001
        typer.echo(f"Failed to revoke API key: {exc}", err=True)
        raise typer.Exit(code=1)

    typer.echo(f"API key '{key_id}' revoked.")


@api_key_app.command("rotate")
def api_key_rotate_cmd(
    key_id: Annotated[
        str,
        typer.Argument(
            help="Public key_id to rotate. An id that starts with - goes last, after --."
        ),
    ],
    overlap_seconds: Annotated[
        Optional[int],  # noqa: UP007
        typer.Option(
            "--overlap-seconds",
            min=0,
            help=(
                "Overlap window (seconds) during which BOTH keys stay valid. "
                "Default: NOVA_API_KEY_ROTATE_OVERLAP_S or 86400 (24h)."
            ),
        ),
    ] = None,
    rotated_by: Annotated[
        str,
        typer.Option("--rotated-by", help="Actor recorded in the audit log."),
    ] = "cli",
    db_path: Annotated[
        Optional[Path],  # noqa: UP007
        typer.Option("--db-path", help=_DB_PATH_HELP),
    ] = None,
    config: _ConfigOption = None,
) -> None:
    """Rotate an API key: mint a successor and print it ONCE (ADR-0193 D3).

    The successor inherits the predecessor's owner, roles, workspace, and
    expiry. Both keys stay valid for the overlap window; after it elapses the
    predecessor is auto-revoked (checked at verify time — no background job).
    A zero-downtime credential swap for deployed agents.

    Scope: single server.

    \b
    Examples:
      nova server api-key rotate a1b2c3d4
      nova server api-key rotate a1b2c3d4 --overlap-seconds 3600
    """
    require_local_path(db_path, "--db-path")
    require_utf8(key_id, "KEY_ID")
    db_path = _server_registry(db_path, config, access="change")
    from novafabric.server.api_keys import (
        RevokedKeyError,
        RotateOverlapError,
        UnknownKeyError,
        rotate_key,
    )

    try:
        key, record = rotate_key(
            key_id,
            actor=rotated_by,
            overlap_seconds=overlap_seconds,
            db_path=db_path,
        )
    except UnknownKeyError as exc:
        typer.echo(str(exc.args[0]) if exc.args else str(exc), err=True)
        raise typer.Exit(code=1)
    except RotateOverlapError as exc:
        typer.echo(f"Error: {exc}. No key was rotated.", err=True)
        raise typer.Exit(code=2) from None
    except RevokedKeyError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1)
    except Exception as exc:  # noqa: BLE001
        typer.echo(f"Failed to rotate API key: {exc}", err=True)
        raise typer.Exit(code=1)

    overlap = record["rotate_overlap_seconds"]
    expires_at, window_end = record["expires_at"], record["rotate_expires_at"]
    if expires_at is not None and datetime.fromisoformat(expires_at) < datetime.fromisoformat(
        window_end
    ):
        validity = (
            f"Both keys expire at {expires_at}, before the overlap window of {overlap}s ends."
        )
    else:
        validity = (
            f"Both keys stay valid for the overlap window of {overlap}s "
            f"(predecessor auto-revokes after {window_end})."
        )
    typer.echo(f"API key rotated (successor key_id: {record['key_id']}). {validity}")
    typer.echo(
        "This successor key is shown once and cannot be recovered — store it now:"
    )
    typer.echo(key)


# ---------------------------------------------------------------------------
# Private helpers
# ---------------------------------------------------------------------------


def _workspace_cell(workspace: Optional[str]) -> str:  # noqa: UP007
    """A key's workspace for a table: a blank name in quotes, so it is not taken for none."""
    import json

    if workspace is None:
        return "—"
    return workspace if workspace.strip() else json.dumps(workspace)


def _resolve_key_path(key_path: Optional[Path]) -> Path:  # noqa: UP007
    """Resolve the offline key path from arg, env, or default."""
    import os

    if key_path:
        return key_path
    env_val = os.environ.get("NOVAFABRIC_OFFLINE_KEY_PATH")
    if env_val:
        return Path(env_val)
    return _nf_paths.keys_dir() / "offline-key.pem"


#: Longest ``--expires-in`` accepted, the same ceiling as the REST API's
#: ``expires_in_days`` (``server/routes/api_keys.py``). Past ~2.9 million days
#: the expiry date overflowed ``datetime`` and the command crashed.
_MAX_EXPIRY_DAYS = 3650


def _parse_days(value: str) -> int:
    """Parse a duration like ``90d`` or ``30`` into 1 to ``_MAX_EXPIRY_DAYS`` days.

    Anything else — ``2w``, ``12h``, ``0``, a negative count, more than ten
    years, a non-ASCII digit such as ``²`` — is a usage error (exit 2), not a
    ``ValueError``/``OverflowError`` traceback or a silently accepted zero
    (review cli-b-16). The ceiling matches the REST API's ``expires_in_days``.
    """
    text = value.strip()
    digits = text[:-1] if text.endswith("d") else text
    # Without leading zeros and compared by length first: int() refuses past 4,300 digits.
    significant = digits.lstrip("0")
    if not (digits.isascii() and digits.isdigit()) or not significant:
        raise typer.BadParameter(
            f"{value!r} is not a positive number of days (e.g. 90d or 30)",
            param_hint="'--expires-in'",
        )
    if len(significant) > len(str(_MAX_EXPIRY_DAYS)) or int(significant) > _MAX_EXPIRY_DAYS:
        raise typer.BadParameter(
            f"{value!r} is more than {_MAX_EXPIRY_DAYS} days (ten years)",
            param_hint="'--expires-in'",
        )
    return int(significant)
