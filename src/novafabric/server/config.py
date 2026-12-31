"""Server configuration model for `nova server start`.

ADR-0029: YAML config at ~/.config/novafabric/server.yaml or --config path.
Environment-variable overrides follow the NOVAFABRIC_SERVER_* convention.
Secrets (postgres_dsn, offline_key_path) are NEVER in the YAML body —
they must be supplied via env vars only.
"""

from __future__ import annotations

import difflib
import ipaddress
import logging
import os
import ssl
import types
import typing
from collections.abc import Mapping
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

import yaml
from pydantic import BaseModel, Field, PrivateAttr, TypeAdapter, field_validator, model_validator
from pydantic import ValidationError as PydanticValidationError

from novafabric import _bounded_read, _bounded_yaml
from novafabric._safe_path import require_path_segment
from novafabric._token_env import read_token_env
from novafabric.server._protections import duplicate_yaml_keys, is_service_link, near_miss
from novafabric.server.saml import SamlConfig

logger = logging.getLogger(__name__)


class InsecureBindError(ValueError):
    """``insecure_no_auth`` combined with a non-loopback bind host (ADR-0184).

    Raised unless the operator also confirms with ``i_know_this_is_public``.
    Subclasses ``ValueError`` so pydantic surfaces it as a validation error.
    """


def _is_loopback_host(host: str) -> bool:
    """True for loopback bind hosts (127.0.0.0/8, ::1, 'localhost')."""
    name = host.strip().lower()
    if name == "localhost":
        return True
    try:
        return ipaddress.ip_address(name).is_loopback
    except ValueError:
        return False


def check_insecure_bind(config: "ServerConfig") -> None:
    """Refuse insecure-no-auth on a non-loopback bind without confirmation.

    ADR-0184: anonymous admin on a network-reachable interface must be a
    doubly-explicit choice. Raises :class:`InsecureBindError` when
    ``insecure_no_auth`` is set, the bind host is non-loopback, and
    ``i_know_this_is_public`` is not.
    """
    if (
        config.insecure_no_auth
        and not _is_loopback_host(config.host)
        and not config.i_know_this_is_public
    ):
        raise InsecureBindError(
            f"Refusing to start: insecure-no-auth with non-loopback bind host "
            f"{config.host!r} would expose anonymous admin to the network. "
            f"Pass --i-know-this-is-public to confirm, or drop "
            f"--insecure-no-auth (ADR-0184)."
        )


_TRUE_VALUES = frozenset({"1", "true", "yes", "on"})
_FALSE_VALUES = frozenset({"0", "false", "no", "off"})


def _env_bool(name: str, value: str) -> bool:
    """A boolean override. A typo used to read as false, which switched off TLS,
    step-up or key binding without a word."""
    text = value.strip().lower()
    if text in _TRUE_VALUES:
        return True
    if text in _FALSE_VALUES:
        return False
    raise ValueError(f"{name} must be one of 1/true/yes/on or 0/false/no/off")


class MissingPostgresDsnError(ValueError):
    """The postgres backend is selected and ``NOVAFABRIC_POSTGRES_DSN`` is unset."""


def check_postgres_dsn(config: "ServerConfig") -> None:
    """Refuse the postgres backend without a DSN.

    Such a server used to start, report ``postgres``, and write its data to a
    new SQLite ``registry.db``. Not a model validator: ``--backend`` is applied
    after the config is loaded, and ``nova doctor`` loads this state to report it.
    """
    if config.backend == "postgres" and not (config.postgres_dsn or "").strip():
        raise MissingPostgresDsnError(
            "Refusing to start: the backend is postgres but NOVAFABRIC_POSTGRES_DSN "
            "is not set. Export it (environment only; server.yaml ignores it), or "
            "select the sqlite backend."
        )


class OidcConfig(BaseModel):
    issuer_url: str = ""
    audience: str = ""

    @property
    def enabled(self) -> bool:
        return bool(self.issuer_url and self.audience)


class ScimConfig(BaseModel):
    """SCIM 2.0 provisioning flag (ADR-0139). Default off — endpoints 404."""

    enabled: bool = False
    # ADR-0139 D3: operator-declared IdP group displayName → RBAC role map.
    # Empty by default (no group grants any role). Validated against the six
    # roles; the SCIM Group route wiring resolves membership through it.
    group_role_map: dict[str, str] = Field(default_factory=dict)

    @field_validator("group_role_map")
    @classmethod
    def _validate_group_role_map(cls, value: dict[str, str]) -> dict[str, str]:
        # Reuse the resolver's validation so config and runtime agree on the
        # six-role vocabulary; raises on any unknown target role.
        from novafabric.server.scim_group_mapping import GroupRoleMapping

        GroupRoleMapping.from_config(value)
        return value

    def role_mapping(self) -> Any:
        """Build the validated :class:`GroupRoleMapping` for this config."""
        from novafabric.server.scim_group_mapping import GroupRoleMapping

        return GroupRoleMapping.from_config(self.group_role_map)


class RateLimitClassConfig(BaseModel):
    """One limit class: sustained ``rate`` (tokens/second) + ``burst`` capacity."""

    rate: float = Field(gt=0, allow_inf_nan=False)
    burst: int = Field(ge=1)


class WorkspaceQuotaConfig(BaseModel):
    """One workspace's budget inside ``quota.workspaces`` (ADR-0208 D3).

    Same four keys and semantics as the global :class:`QuotaConfig`
    (``0`` = unlimited); validation mirrors ``_hard_at_least_soft``.
    """

    max_capsules_soft: int = Field(default=0, ge=0)
    max_capsules_hard: int = Field(default=0, ge=0)
    max_bytes_soft: int = Field(default=0, ge=0)
    max_bytes_hard: int = Field(default=0, ge=0)

    @model_validator(mode="after")
    def _hard_at_least_soft(self) -> "WorkspaceQuotaConfig":
        for kind in ("capsules", "bytes"):
            soft = getattr(self, f"max_{kind}_soft")
            hard = getattr(self, f"max_{kind}_hard")
            if soft and hard and hard < soft:
                raise ValueError(
                    f"quota.workspaces.<slug>.max_{kind}_hard ({hard}) must be"
                    f" >= max_{kind}_soft ({soft})"
                )
        return self

    @property
    def any_limit(self) -> bool:
        """True when at least one of the four limits is non-zero."""
        return any(
            (
                self.max_capsules_soft,
                self.max_capsules_hard,
                self.max_bytes_soft,
                self.max_bytes_hard,
            )
        )


class OrgQuotaConfig(WorkspaceQuotaConfig):
    """One organization's budget inside ``quota.orgs`` (ADR-0294 D1, experimental).

    Same four keys and semantics as :class:`WorkspaceQuotaConfig`
    (``0`` = unlimited), enforced against the sum of the org's workspaces'
    metered counters.
    """

    @model_validator(mode="after")
    def _hard_at_least_soft(self) -> "OrgQuotaConfig":
        for kind in ("capsules", "bytes"):
            soft = getattr(self, f"max_{kind}_soft")
            hard = getattr(self, f"max_{kind}_hard")
            if soft and hard and hard < soft:
                raise ValueError(
                    f"quota.orgs.<slug>.max_{kind}_hard ({hard}) must be"
                    f" >= max_{kind}_soft ({soft})"
                )
        return self


class QuotaConfig(BaseModel):
    """Storage quotas (ADR-0179 second slice, experimental).

    ``0`` means unlimited. Warn-then-reject enforcement at the capsule-ingest
    routes lives in ``novafabric.server.quotas``; it activates only when
    ``rate_limits.enabled`` is true and at least one limit is non-zero.

    ``workspaces`` (ADR-0208 D3, experimental) — additive per-workspace-slug
    budgets checked against **metered** counters alongside the unchanged
    global check. An absent/empty map keeps behavior byte-identical.
    """

    max_capsules_soft: int = Field(default=0, ge=0)
    max_capsules_hard: int = Field(default=0, ge=0)
    max_bytes_soft: int = Field(default=0, ge=0)
    max_bytes_hard: int = Field(default=0, ge=0)
    workspaces: dict[str, WorkspaceQuotaConfig] = Field(default_factory=dict)
    #: ADR-0294 D1 (experimental): per-org budgets over the sum of the org's
    #: workspaces' metered counters. Absent/empty ⇒ byte-identical behavior.
    orgs: dict[str, OrgQuotaConfig] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _hard_at_least_soft(self) -> "QuotaConfig":
        for kind in ("capsules", "bytes"):
            soft = getattr(self, f"max_{kind}_soft")
            hard = getattr(self, f"max_{kind}_hard")
            if soft and hard and hard < soft:
                raise ValueError(
                    f"quota.max_{kind}_hard ({hard}) must be >= "
                    f"quota.max_{kind}_soft ({soft})"
                )
        return self


class UsageConfig(BaseModel):
    """``server.usage`` block (ADR-0208 P1, experimental).

    All of it inert unless ``server.rate_limits.enabled`` (the existing
    experimental master switch); ``metering_enabled`` is the accounting
    kill-switch that keeps rate limits on while metering is off. Defaults are
    the normative numbers from ``the private design/spec/usage-metering-v0.md``.
    """

    metering_enabled: bool = True
    #: ``api_requests`` accumulator flush interval (never a per-request write).
    flush_interval_s: float = Field(default=60.0, gt=0, allow_inf_nan=False)
    #: LRU bound on the accumulator map (ADR-0179 bucket-map discipline).
    accumulator_max_entries: int = Field(default=10_000, ge=1)
    #: Monthly rollup retention (chargeback rows).
    rollup_retention_months: int = Field(default=24, ge=1)
    #: Raw ledger retention after a period is finalized.
    ledger_retention_months: int = Field(default=3, ge=1)


class ApiKeysConfig(BaseModel):
    """``server.api_keys`` block (ADR-0294 D2, experimental).

    ``enforce_workspace_binding`` — when true, a request authenticated by an
    ADR-0193 API key that carries a workspace binding is refused (403) if the
    bound workspace does not exist, if the request declares a different
    workspace, or if the route is not open to bound keys
    (``server.key_binding.ROUTE_BINDING``). Default false: the binding stays
    attribution-only.
    """

    enforce_workspace_binding: bool = False


class ReplaysConfig(BaseModel):
    """``server.replays`` block (experimental).

    ``allow_mocked`` — a ``mocked`` replay runs the command recorded in the
    capsule on the server host, in a sandbox (bubblewrap) and with a fixed list of
    environment variables. Capsules are uploaded by writers, so it is refused unless
    this is set, and then needs the ``admin`` role. ``forensic`` and ``dry_run`` run nothing.

    ``max_concurrent`` — how many replays one server process runs at once. Each is a thread
    that holds its run in memory; while this many run, ``POST /v0/replays`` answers 503.
    """

    allow_mocked: bool = False
    max_concurrent: int = Field(default=16, ge=1, le=256)


class IngestConfig(BaseModel):
    """``server.ingest`` block (ADR-0203 P1, experimental).

    Bounds the capsule-ingest surface (``POST /v0/capsules``): request-size
    cap, disk-spool chunk size, and zip-bomb guards. All byte/entry keys and
    ``zip_max_ratio`` accept ``0`` = disabled (escape hatch, discouraged).
    Defaults are the normative numbers from
    ``the private design/spec/ingest-hardening-v0.md``.
    """

    #: Cap on the request body of POST /v0/capsules. 0 = unlimited.
    max_upload_bytes: int = Field(default=268_435_456, ge=0)  # 256 MiB
    #: Upload bytes of all requests in hand together (503 past it). 0 = unlimited.
    max_inflight_upload_bytes: int = Field(default=1_073_741_824, ge=0)  # 1 GiB
    #: Read/decompress chunk size; peak per-request memory is O(this).
    spool_chunk_bytes: int = Field(default=1_048_576, ge=65_536)  # 1 MiB
    #: Max members in the archive (central directory AND streamed count).
    zip_max_entries: int = Field(default=10_000, ge=0)
    #: Cap on total decompressed bytes across all members. 0 = disabled.
    zip_max_uncompressed_bytes: int = Field(default=2_147_483_648, ge=0)  # 2 GiB
    #: Max compression ratio (uncompressed/compressed), per member (past the
    #: 1 MiB floor) and for the archive total. 0 = disabled.
    zip_max_ratio: float = Field(default=100.0, ge=0, allow_inf_nan=False)
    #: B15: how many capsules one worker may unpack at once. Unpacking is
    #: blocking CPU+disk work; before this existed it ran inline on the event
    #: loop, so a worker served exactly one upload at a time and a fleet
    #: measured ingest capacity as workers / service_time (61.6 req/s on
    #: 8 workers). It now runs in the threadpool, bounded here so that raising
    #: concurrency cannot turn into unbounded concurrent extraction.
    max_concurrent_unpack: int = Field(default=16, ge=1, le=256)


class BulkConfig(BaseModel):
    """``server.bulk`` block (ADR-0206 P1, experimental).

    ``max_items`` bounds one ``POST /v0/capsules/bulk-delete`` request
    (default 100, hard ceiling 1000 — spec ``bulk-ops-pagination-v0``).
    """

    max_items: int = Field(default=100, ge=1, le=1000)


class PaginationConfig(BaseModel):
    """``server.pagination`` block (ADR-0206 P1, experimental).

    ``legacy_offset_cursors`` — accept v0 ``{"offset": N}`` cursors on the
    capsules list route for one deprecation cycle (ADR-0188). Flipped to
    ``False`` at sunset; a legacy cursor then decodes as ``invalid_cursor``.
    """

    legacy_offset_cursors: bool = True


class RateLimitsConfig(BaseModel):
    """``server.rate_limits`` block (ADR-0179, experimental).

    Additive and **disabled by default** — an absent block or ``enabled: false``
    means the limiter is fully inert and upgrading changes zero behavior.
    Per-class defaults are the normative budgets from
    ``the private design/spec/rate-limiting-quotas-v0.md``.
    """

    enabled: bool = False
    ingest: RateLimitClassConfig = Field(
        default_factory=lambda: RateLimitClassConfig(rate=100, burst=200)
    )
    read: RateLimitClassConfig = Field(
        default_factory=lambda: RateLimitClassConfig(rate=50, burst=100)
    )
    admin: RateLimitClassConfig = Field(
        default_factory=lambda: RateLimitClassConfig(rate=10, burst=20)
    )
    # Storage quotas (second slice) — warn-then-reject at capsule ingest;
    # enforcement in novafabric.server.quotas. Absent ⇒ no quota checks.
    quota: QuotaConfig | None = None
    # Rejections of one key within one window that trigger the audit event.
    audit_threshold_rejections: int = Field(default=100, ge=1)
    audit_window_seconds: int = Field(default=60, ge=1)


class WebhooksConfig(BaseModel):
    """``server.webhooks`` block (ADR-0205, experimental).

    Additive and **disabled by default** — an absent block or
    ``enabled: false`` means no dispatch worker thread starts and server
    behavior is byte-identical to a build without the feature. The CRUD
    routes remain mounted (registry rows only); ping/redeliver require the
    dispatcher and answer 409 while it is disabled.
    """

    enabled: bool = False
    queue_max: int = Field(default=1000, ge=1)
    max_attempts: int = Field(default=5, ge=1, le=10)
    timeout_s: float = Field(default=5.0, gt=0, allow_inf_nan=False)
    delivery_retention_days: int = Field(default=30, ge=1)
    delivery_retention_rows: int = Field(default=10_000, ge=1)
    allow_insecure_url: bool = False
    # SSRF guard opt-out: permit webhook targets on private/link-local/reserved
    # networks. Default false (secure); self-hosted deployments that legitimately
    # post to internal hosts set this. Loopback is always allowed.
    allow_internal_targets: bool = False


class ObservabilityConfig(BaseModel):
    """Self-observability surface controls (ADR-0182, experimental).

    ``metrics_exempt`` — when True, ``/metrics`` is served without auth.
    Default False (gated): only exempt when the listener is loopback-only or
    the scrape network is isolated (ADR-0182 D1).

    ``self_tracing`` — ADR-0182 D5: opt-in, **default OFF**. When enabled the
    server emits one OTel span per HTTP request (route template, method,
    status, duration — never bodies, auth headers, or tenant identifiers)
    into ``self_tracing_endpoint``. This is explicitly *not* telemetry: spans
    never leave the deployment.

    ``self_tracing_endpoint`` — OTLP/HTTP traces URL. ``None`` means the local
    serve OTLP ingest (``http://127.0.0.1:4321/api/otlp/v1/traces``).
    Non-loopback hosts are refused at startup unless
    ``NOVAFABRIC_SELF_TRACE_ALLOW_REMOTE=1`` (no-phone-home guarantee).
    """

    metrics_exempt: bool = False
    self_tracing: bool = False
    self_tracing_endpoint: str | None = None


class CapsuleStoreConfig(BaseModel):
    """``server.capsule_store`` block: where accepted capsules are kept.

    ``filesystem`` (default) is the server's capsule directory. ``s3``
    (experimental) is an S3-compatible bucket, and is selected only here or by
    ``NOVAFABRIC_SERVER_CAPSULE_STORE_BACKEND``, never because S3 variables are
    set. Credentials are not part of the config: they come from the usual AWS
    environment variables, files or instance role.
    """

    backend: Literal["filesystem", "s3"] = "filesystem"
    bucket: str = ""
    prefix: str = "nova"
    #: None = AWS S3. Plain ``http`` is accepted for loopback only, unless
    #: ``allow_insecure_endpoint`` is set (a private network you trust).
    endpoint_url: str | None = None
    allow_insecure_endpoint: bool = False
    #: s3 only. The server refuses to start unless the bucket's default retention is
    #: Object Lock COMPLIANCE, and refuses a publish whose objects do not read back
    #: locked. It sets no lock itself: the bucket's default retention does.
    require_object_lock: bool = False
    #: s3 only. Capsules one worker may hold downloaded at once (get, evidence export,
    #: seal verification); the next one is ``503`` with ``Retry-After``.
    max_concurrent_downloads: int = Field(default=16, ge=1, le=256)

    @field_validator("prefix")
    @classmethod
    def _safe_prefix(cls, value: str) -> str:
        value = value.removesuffix("/")
        for segment in value.split("/") if value else []:
            require_path_segment(segment, "capsule_store.prefix")
        return value

    @model_validator(mode="after")
    def _complete(self) -> "CapsuleStoreConfig":
        if self.backend != "s3":
            if self.require_object_lock:
                raise ValueError(
                    "capsule_store.require_object_lock applies to backend: s3; the "
                    "filesystem store has no Object Lock"
                )
            return self
        if not self.bucket:
            raise ValueError("capsule_store.bucket is required with backend: s3")
        if self.endpoint_url is not None:
            url = urlsplit(self.endpoint_url)
            if url.scheme not in ("http", "https") or not url.hostname:
                raise ValueError("capsule_store.endpoint_url must be an http(s) URL")
            if url.username or url.password:
                raise ValueError("capsule_store.endpoint_url must not carry credentials")
            if url.scheme == "http" and not (
                self.allow_insecure_endpoint or _is_loopback_name(url.hostname)
            ):
                raise ValueError(
                    "capsule_store.endpoint_url is plain http to a host that is not "
                    "loopback; use https or set allow_insecure_endpoint"
                )
        return self


def _is_loopback_name(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def check_capsule_store_compatibility(config: "ServerConfig") -> None:
    """Refuse features that measure the local capsule directory with another store."""
    rl = config.rate_limits
    if config.capsule_store.backend == "filesystem" or not rl.enabled:
        return
    if rl.quota is not None or config.usage.metering_enabled:
        raise ValueError(
            "storage quotas and usage metering read the local capsule directory and "
            "are not supported with the s3 capsule store; remove rate_limits.quota "
            "and usage.metering_enabled"
        )


class UnpartitionedStoreError(ValueError):
    """More than one organization exists while the capsule store is shared.

    Raised unless the operator confirms with ``i_accept_shared_capsule_store``.
    Subclasses ``ValueError`` so pydantic surfaces it as a validation error,
    matching :class:`InsecureBindError`.
    """


def check_multi_org_shared_store(
    config: "ServerConfig", org_count: int
) -> None:
    """Refuse to serve multiple organizations from one shared capsule store.

    ADR-0178 layered organizations/workspaces over the ``tenant_id`` RLS key,
    which protects **metadata rows** — not **capsule bytes**. The capsule
    directory is resolved without reference to the auth context, so
    ``GET /capsules`` enumerates every organization's capsules to any
    authenticated reader, and ``GET /capsules/{run_id}`` serves any of them by
    id. The tenant-scoped metadata write is best-effort and, on the shipped
    auth path, does not fire at all.

    Rather than let that gap be discovered in production, a deployment that
    has actually created more than one organization must acknowledge it. This
    narrows a *claim* — it does not fix the isolation gap; the remediation
    options are in ``the private design/security-reviews/2026-07-18-capsule-store-tenant-
    isolation.md`` and are gated on Security-Architect review.

    Single-organization deployments — the default, and the only shape the
    bootstrap creates — are unaffected.
    """
    if org_count > 1 and config.capsule_store.backend != "filesystem":
        raise UnpartitionedStoreError(
            f"Refusing to start: {org_count} organizations exist, and the s3 capsule "
            "store is for a single organization only."
        )
    if org_count > 1 and not config.i_accept_shared_capsule_store:
        raise UnpartitionedStoreError(
            f"Refusing to start: {org_count} organizations exist, but the "
            f"capsule store is NOT tenant-partitioned — any authenticated "
            f"reader can list and fetch every organization's capsules "
            f"(ADR-0178, see the private design/security-reviews/"
            f"2026-07-18-capsule-store-tenant-isolation.md). Server mode is "
            f"single-tenant-safe only today. Pass "
            f"--i-accept-shared-capsule-store (or set "
            f"NOVAFABRIC_SERVER_I_ACCEPT_SHARED_CAPSULE_STORE=1) to run "
            f"anyway, or keep a single organization."
        )


class StepUpConfig(BaseModel):
    """Step-up (fresh-auth) gate for destructive actions (ADR-0246 slice 1).

    Off by default (experimental); flipping the server-mode default on is
    deferred until the ADR-0228 authorization model lands. Freshness applies
    to credentials carrying ``auth_time``/``iat``; API keys and the local
    token are exempt in this slice.
    """

    enabled: bool = False
    max_age_seconds: int = Field(default=300, ge=1)


class TlsConfigError(ValueError):
    """The TLS configuration is unusable (missing/unreadable material)."""


class TlsConfig(BaseModel):
    """First-party TLS on the server listener (ADR-0241 slice 1).

    ADR-0029 documented ``tls.enabled`` / ``tls.cert_path`` / ``tls.key_path``
    without an implementation; this block makes them real. ``enabled: true``
    requires both paths; :func:`check_tls_config` (run at launch, not at model
    construction) verifies the files can be loaded as a pair and the private key is
    owner-only (not group/world readable) — the same posture as ``offline_key_path``.
    mTLS client-certificate verification is a later ADR-0241 slice.
    """

    enabled: bool = False
    cert_path: str | None = None
    key_path: str | None = None


def check_tls_config(tls: TlsConfig) -> None:
    """Fail closed on unusable TLS material. Call before binding a listener."""
    if not tls.enabled:
        return
    if not tls.cert_path or not tls.key_path:
        raise TlsConfigError(
            "tls.enabled requires both tls.cert_path and tls.key_path "
            "(NOVA_TLS_CERT_PATH / NOVA_TLS_KEY_PATH)"
        )
    cert = Path(tls.cert_path)
    key = Path(tls.key_path)
    for name, path in (("tls.cert_path", cert), ("tls.key_path", key)):
        _require_readable_file(name, path)
    mode = key.stat().st_mode & 0o077
    if mode != 0:
        raise TlsConfigError(
            f"tls.key_path {key} is group/world-accessible "
            f"(mode {oct(key.stat().st_mode & 0o777)}); chmod 600 it"
        )
    _require_loadable_pair(cert, key)


def _require_readable_file(name: str, path: Path) -> None:
    try:
        if not path.is_file():
            raise TlsConfigError(f"{name} does not exist: {path}")
        with path.open("rb") as handle:
            handle.read(1)
    except OSError as exc:
        reason = exc.strerror or type(exc).__name__
        raise TlsConfigError(f"{name} {path} is not readable ({reason})") from None


def _require_loadable_pair(cert: Path, key: Path) -> None:
    """Load the pair as uvicorn will, so what it cannot load is refused before a start.

    The messages name the file and OpenSSL's reason, never what the file holds.
    """

    def no_password() -> str:
        # Without this OpenSSL asks for the passphrase on the terminal.
        raise TlsConfigError(
            f"tls.key_path {key} is encrypted; the server cannot ask for its "
            "passphrase, so give it an unencrypted key with mode 600"
        )

    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    try:
        context.load_cert_chain(cert, key, password=no_password)
    except ssl.SSLError as exc:
        if exc.reason == "KEY_VALUES_MISMATCH":
            raise TlsConfigError(
                f"tls.key_path {key} is not the private key of the certificate {cert}"
            ) from None
        reason = exc.reason or "not PEM"
        if b"-----BEGIN CERTIFICATE-----" not in cert.read_bytes():
            problem = f"tls.cert_path {cert} is not a PEM certificate"
        elif b"PRIVATE KEY-----" not in key.read_bytes():
            problem = f"tls.key_path {key} is not a PEM private key"
        else:
            problem = f"tls.cert_path {cert} and tls.key_path {key} cannot be loaded"
        raise TlsConfigError(f"{problem} ({reason})") from None
    except OSError as exc:
        reason = exc.strerror or type(exc).__name__
        raise TlsConfigError(
            f"tls.cert_path {cert} and tls.key_path {key} cannot be loaded ({reason})"
        ) from None


class ServerConfig(BaseModel):
    #: The YAML file this configuration was read from, when there was one.
    _source_path: Path | None = PrivateAttr(default=None)

    host: str = Field(default="127.0.0.1")
    port: int = Field(default=7433, ge=1, le=65535)
    # "sqlite" or "postgres"
    backend: str = Field(default="sqlite")
    # SQLite db path — None means default (~/.novafabric/registry.db)
    db_path: str | None = None
    # OIDC — issuer_url="" means auth disabled
    oidc: OidcConfig = Field(default_factory=OidcConfig)
    # SAML SSO (ADR-0138, experimental partial) — absent block ⇒ backend disabled
    saml: SamlConfig | None = None
    # SCIM provisioning (ADR-0139) — disabled by default; also requires the
    # NOVAFABRIC_SCIM_TOKEN secret before the /scim/v2 endpoints activate.
    scim: ScimConfig = Field(default_factory=ScimConfig)
    # Self-observability surface (ADR-0182, experimental) — /metrics gating.
    observability: ObservabilityConfig = Field(default_factory=ObservabilityConfig)
    # API rate limiting (ADR-0179, experimental) — disabled by default.
    rate_limits: RateLimitsConfig = Field(default_factory=RateLimitsConfig)
    # Ingest hardening (ADR-0203, experimental) — safe defaults apply when
    # the block is absent.
    ingest: IngestConfig = Field(default_factory=IngestConfig)
    # Largest request body read, in bytes (413 past it). Capsule upload keeps its
    # own bound, ``ingest.max_upload_bytes``.
    max_body_bytes: int = Field(default=16_777_216, ge=1)  # 16 MiB
    # Request-body bytes held at once on every route but the capsule upload
    # (503 past it). 0 = unlimited. Uploads: ``ingest.max_inflight_upload_bytes``.
    max_inflight_body_bytes: int = Field(default=67_108_864, ge=0)  # 64 MiB
    # Bulk capsule operations (ADR-0206, experimental) — batch-size bound.
    bulk: BulkConfig = Field(default_factory=BulkConfig)
    # Usage metering (ADR-0208, experimental) — inert unless
    # rate_limits.enabled; metering_enabled is the accounting kill-switch.
    usage: UsageConfig = Field(default_factory=UsageConfig)
    # API-key policy (ADR-0294 D2, experimental) — binding enforcement off by default.
    api_keys: ApiKeysConfig = Field(default_factory=ApiKeysConfig)
    # Which replay modes POST /v0/replays may run — command execution off by default.
    replays: ReplaysConfig = Field(default_factory=ReplaysConfig)
    # Keyset-pagination cursor policy (ADR-0206, experimental).
    pagination: PaginationConfig = Field(default_factory=PaginationConfig)

    # Webhook subscription registry (ADR-0205, experimental) — disabled by
    # default; off ⇒ no dispatch worker thread, byte-identical behavior.
    webhooks: WebhooksConfig = Field(default_factory=WebhooksConfig)

    # Step-up fresh-auth gate for destructive actions (ADR-0246, experimental).
    step_up: StepUpConfig = Field(default_factory=StepUpConfig)
    # First-party listener TLS (ADR-0241 slice 1) — off by default; the
    # reverse-proxy posture remains supported.
    tls: TlsConfig = Field(default_factory=TlsConfig)

    # ADR-0184 (experimental): explicit opt-out from local-token auth.
    # True restores the pre-0184 anonymous-admin behaviour when OIDC is off.
    insecure_no_auth: bool = False
    # ADR-0184: second confirmation required to combine insecure_no_auth with
    # a non-loopback bind host (see check_insecure_bind).
    i_know_this_is_public: bool = False

    # Enterprise-hardening (2026-07-24): the RFC 8628 device-grant demo flow
    # (/v0/auth/device/code, /token, /approve) mints short-lived HS256 tokens
    # that the real verifier (JWKS/RS256 or the opaque local token) never
    # honours — it is local/testing scaffolding only, and /approve is
    # unauthenticated. It is therefore OFF by default and must be explicitly
    # enabled (env NOVAFABRIC_SERVER_DEMO_DEVICE_GRANT) so no production
    # deployment exposes an unauthenticated role-approval surface.
    demo_device_grant: bool = False

    # Where accepted capsules are kept (s3 is experimental, opt-in).
    capsule_store: CapsuleStoreConfig = Field(default_factory=CapsuleStoreConfig)

    # ADR-0178 (2026-07-18): the capsule store is NOT tenant-partitioned — it
    # is one directory shared by every org, and `GET /capsules` lists all of
    # it to any authenticated reader. Isolation exists only in the metadata
    # store (RLS), and that write is best-effort. Server mode is therefore
    # single-tenant-safe only. Set this to acknowledge the limitation and run
    # more than one organization anyway (see check_multi_org_shared_store).
    i_accept_shared_capsule_store: bool = False

    # Secrets — only from env vars, never from YAML
    postgres_dsn: str | None = Field(default=None, exclude=True)
    offline_key_path: str | None = Field(default=None, exclude=True)
    scim_token: str | None = Field(default=None, exclude=True)
    # ADR-0184: resolved local auth token (env NOVAFABRIC_SERVER_TOKEN →
    # token file → fresh). Never from YAML; resolved lazily when unset.
    local_token: str | None = Field(default=None, exclude=True)

    # ------------------------------------------------------------------ #

    def secret_paths(self) -> tuple[Path, ...]:
        """The server's own files this configuration names: none is a replay's to read."""
        named = (self.db_path, self.offline_key_path, self.tls.cert_path, self.tls.key_path)
        source = () if self._source_path is None else (self._source_path,)
        return (*source, *(Path(p).expanduser() for p in named if p))

    @model_validator(mode="after")
    def _apply_env_overrides(self) -> "ServerConfig":
        """Apply NOVAFABRIC_SERVER_* environment variable overrides."""
        if val := os.environ.get("NOVAFABRIC_SERVER_HOST"):
            self.host = val
        val = os.environ.get("NOVAFABRIC_SERVER_PORT")
        if val and not is_service_link("NOVAFABRIC_SERVER_PORT", val):
            self.port = int(val)
        if val := os.environ.get("NOVAFABRIC_SERVER_BACKEND"):
            self.backend = val
        if val := os.environ.get("NOVAFABRIC_SERVER_DB_PATH"):
            self.db_path = val
        if val := os.environ.get("NOVAFABRIC_POSTGRES_DSN"):
            self.postgres_dsn = val
        if val := os.environ.get("NOVAFABRIC_OFFLINE_KEY_PATH"):
            self.offline_key_path = val
        if val := os.environ.get("NOVAFABRIC_SERVER_STEP_UP_ENABLED"):
            self.step_up.enabled = _env_bool("NOVAFABRIC_SERVER_STEP_UP_ENABLED", val)
        if val := os.environ.get("NOVAFABRIC_SERVER_STEP_UP_MAX_AGE_SECONDS"):
            self.step_up.max_age_seconds = int(val)
        if val := os.environ.get("NOVA_TLS_ENABLED"):
            self.tls.enabled = _env_bool("NOVA_TLS_ENABLED", val)
        if val := os.environ.get("NOVA_TLS_CERT_PATH"):
            self.tls.cert_path = val
        if val := os.environ.get("NOVA_TLS_KEY_PATH"):
            self.tls.key_path = val
        if val := os.environ.get("NOVAFABRIC_SERVER_SCIM_ENABLED"):
            self.scim.enabled = _env_bool("NOVAFABRIC_SERVER_SCIM_ENABLED", val)
        if val := os.environ.get("NOVAFABRIC_SERVER_METRICS_EXEMPT"):
            self.observability.metrics_exempt = _env_bool("NOVAFABRIC_SERVER_METRICS_EXEMPT", val)
        if val := os.environ.get("NOVAFABRIC_SERVER_SELF_TRACING"):
            self.observability.self_tracing = _env_bool("NOVAFABRIC_SERVER_SELF_TRACING", val)
        if val := os.environ.get("NOVAFABRIC_SERVER_SELF_TRACING_ENDPOINT"):
            self.observability.self_tracing_endpoint = val
        if val := os.environ.get("NOVAFABRIC_SERVER_MAX_BODY_BYTES"):
            self.max_body_bytes = int(val)
        if val := os.environ.get("NOVAFABRIC_SERVER_MAX_INFLIGHT_BODY_BYTES"):
            self.max_inflight_body_bytes = int(val)
        if val := os.environ.get("NOVAFABRIC_SERVER_INGEST_MAX_INFLIGHT_UPLOAD_BYTES"):
            self.ingest.max_inflight_upload_bytes = int(val)
        # ADR-0179 rate-limit overrides (NOVAFABRIC_SERVER_RATE_LIMITS_*)
        if val := os.environ.get("NOVAFABRIC_SERVER_RATE_LIMITS_ENABLED"):
            self.rate_limits.enabled = _env_bool("NOVAFABRIC_SERVER_RATE_LIMITS_ENABLED", val)
        for cls_name in ("ingest", "read", "admin"):
            prefix = f"NOVAFABRIC_SERVER_RATE_LIMITS_{cls_name.upper()}"
            if val := os.environ.get(f"{prefix}_RATE"):
                getattr(self.rate_limits, cls_name).rate = float(val)
            if val := os.environ.get(f"{prefix}_BURST"):
                getattr(self.rate_limits, cls_name).burst = int(val)
        if val := os.environ.get("NOVAFABRIC_SERVER_RATE_LIMITS_AUDIT_THRESHOLD_REJECTIONS"):
            self.rate_limits.audit_threshold_rejections = int(val)
        if val := os.environ.get("NOVAFABRIC_SERVER_RATE_LIMITS_AUDIT_WINDOW_SECONDS"):
            self.rate_limits.audit_window_seconds = int(val)
        # ADR-0203 ingest-hardening overrides (NOVAFABRIC_SERVER_INGEST_*)
        if val := os.environ.get("NOVAFABRIC_SERVER_INGEST_MAX_UPLOAD_BYTES"):
            self.ingest.max_upload_bytes = int(val)
        if val := os.environ.get("NOVAFABRIC_SERVER_INGEST_SPOOL_CHUNK_BYTES"):
            self.ingest.spool_chunk_bytes = int(val)
        if val := os.environ.get("NOVAFABRIC_SERVER_INGEST_ZIP_MAX_ENTRIES"):
            self.ingest.zip_max_entries = int(val)
        if val := os.environ.get("NOVAFABRIC_SERVER_INGEST_ZIP_MAX_UNCOMPRESSED_BYTES"):
            self.ingest.zip_max_uncompressed_bytes = int(val)
        if val := os.environ.get("NOVAFABRIC_SERVER_INGEST_ZIP_MAX_RATIO"):
            self.ingest.zip_max_ratio = float(val)
        # ADR-0262 (B15): bound on concurrent unpacking per worker.
        if val := os.environ.get("NOVAFABRIC_SERVER_INGEST_MAX_CONCURRENT_UNPACK"):
            self.ingest.max_concurrent_unpack = int(val)
        # ADR-0208 usage-metering overrides (NOVAFABRIC_SERVER_USAGE_*)
        if val := os.environ.get("NOVAFABRIC_SERVER_USAGE_METERING_ENABLED"):
            self.usage.metering_enabled = _env_bool("NOVAFABRIC_SERVER_USAGE_METERING_ENABLED", val)
        if val := os.environ.get("NOVAFABRIC_SERVER_USAGE_FLUSH_INTERVAL_S"):
            self.usage.flush_interval_s = float(val)
        if val := os.environ.get("NOVAFABRIC_SERVER_USAGE_ACCUMULATOR_MAX_ENTRIES"):
            self.usage.accumulator_max_entries = int(val)
        if val := os.environ.get("NOVAFABRIC_SERVER_USAGE_ROLLUP_RETENTION_MONTHS"):
            self.usage.rollup_retention_months = int(val)
        if val := os.environ.get("NOVAFABRIC_SERVER_USAGE_LEDGER_RETENTION_MONTHS"):
            self.usage.ledger_retention_months = int(val)
        # ADR-0294 D2: API-key workspace-binding enforcement
        if val := os.environ.get("NOVAFABRIC_SERVER_API_KEYS_ENFORCE_WORKSPACE_BINDING"):
            self.api_keys.enforce_workspace_binding = _env_bool(
                "NOVAFABRIC_SERVER_API_KEYS_ENFORCE_WORKSPACE_BINDING", val
            )
        if val := os.environ.get("NOVAFABRIC_SERVER_REPLAYS_ALLOW_MOCKED"):
            self.replays.allow_mocked = _env_bool("NOVAFABRIC_SERVER_REPLAYS_ALLOW_MOCKED", val)
        if val := os.environ.get("NOVAFABRIC_SERVER_REPLAYS_MAX_CONCURRENT"):
            self.replays.max_concurrent = int(val)
        # ADR-0206 bulk-ops / pagination overrides
        if val := os.environ.get("NOVAFABRIC_SERVER_BULK_MAX_ITEMS"):
            # Route through the model so the 1–1000 bound holds for env too.
            self.bulk = BulkConfig(max_items=int(val))
        if val := os.environ.get(
            "NOVAFABRIC_SERVER_PAGINATION_LEGACY_OFFSET_CURSORS"
        ):
            self.pagination.legacy_offset_cursors = _env_bool(
                "NOVAFABRIC_SERVER_PAGINATION_LEGACY_OFFSET_CURSORS", val
            )

        # ADR-0205 webhook overrides (NOVAFABRIC_SERVER_WEBHOOKS_*; the spec
        # additionally names NOVAFABRIC_WEBHOOKS_QUEUE_MAX for the queue bound).
        if val := os.environ.get("NOVAFABRIC_SERVER_WEBHOOKS_ENABLED"):
            self.webhooks.enabled = _env_bool("NOVAFABRIC_SERVER_WEBHOOKS_ENABLED", val)
        if val := (
            os.environ.get("NOVAFABRIC_WEBHOOKS_QUEUE_MAX")
            or os.environ.get("NOVAFABRIC_SERVER_WEBHOOKS_QUEUE_MAX")
        ):
            self.webhooks.queue_max = int(val)
        if val := os.environ.get("NOVAFABRIC_SERVER_WEBHOOKS_MAX_ATTEMPTS"):
            self.webhooks.max_attempts = int(val)
        if val := os.environ.get("NOVAFABRIC_SERVER_WEBHOOKS_TIMEOUT_S"):
            self.webhooks.timeout_s = float(val)
        if val := os.environ.get("NOVAFABRIC_SERVER_WEBHOOKS_DELIVERY_RETENTION_DAYS"):
            self.webhooks.delivery_retention_days = int(val)
        if val := os.environ.get("NOVAFABRIC_SERVER_WEBHOOKS_DELIVERY_RETENTION_ROWS"):
            self.webhooks.delivery_retention_rows = int(val)
        if val := os.environ.get("NOVAFABRIC_SERVER_WEBHOOKS_ALLOW_INSECURE_URL"):
            self.webhooks.allow_insecure_url = _env_bool(
                "NOVAFABRIC_SERVER_WEBHOOKS_ALLOW_INSECURE_URL", val
            )
        if val := read_token_env("NOVAFABRIC_SCIM_TOKEN"):
            self.scim_token = val
        for field in ("backend", "bucket", "prefix", "endpoint_url"):
            if val := os.environ.get(f"NOVAFABRIC_SERVER_CAPSULE_STORE_{field.upper()}"):
                setattr(self.capsule_store, field, val)
        if val := os.environ.get("NOVAFABRIC_SERVER_CAPSULE_STORE_REQUIRE_OBJECT_LOCK"):
            self.capsule_store.require_object_lock = _env_bool(
                "NOVAFABRIC_SERVER_CAPSULE_STORE_REQUIRE_OBJECT_LOCK", val
            )
        if val := os.environ.get("NOVAFABRIC_SERVER_CAPSULE_STORE_MAX_CONCURRENT_DOWNLOADS"):
            self.capsule_store.max_concurrent_downloads = int(val)
        if val := os.environ.get("NOVAFABRIC_SERVER_CAPSULE_STORE_ALLOW_INSECURE_ENDPOINT"):
            self.capsule_store.allow_insecure_endpoint = _env_bool(
                "NOVAFABRIC_SERVER_CAPSULE_STORE_ALLOW_INSECURE_ENDPOINT", val
            )
        if val := os.environ.get("NOVAFABRIC_SERVER_INSECURE_NO_AUTH"):
            self.insecure_no_auth = _env_bool("NOVAFABRIC_SERVER_INSECURE_NO_AUTH", val)
        if val := os.environ.get("NOVAFABRIC_SERVER_I_KNOW_THIS_IS_PUBLIC"):
            self.i_know_this_is_public = _env_bool("NOVAFABRIC_SERVER_I_KNOW_THIS_IS_PUBLIC", val)
        if val := os.environ.get("NOVAFABRIC_SERVER_I_ACCEPT_SHARED_CAPSULE_STORE"):
            self.i_accept_shared_capsule_store = _env_bool(
                "NOVAFABRIC_SERVER_I_ACCEPT_SHARED_CAPSULE_STORE", val
            )
        if val := read_token_env("NOVAFABRIC_SERVER_TOKEN"):
            self.local_token = val
        if val := os.environ.get("NOVAFABRIC_SERVER_DEMO_DEVICE_GRANT"):
            self.demo_device_grant = _env_bool("NOVAFABRIC_SERVER_DEMO_DEVICE_GRANT", val)
        self._revalidate_after_overrides()
        return self

    def _revalidate_after_overrides(self) -> None:
        """Hold every overridden value to the bounds a ``server.yaml`` value meets.

        The overrides above are plain assignments, which pydantic does not
        validate, so ``NOVAFABRIC_SERVER_INGEST_SPOOL_CHUNK_BYTES=0`` or
        ``…_MAX_CONCURRENT_UNPACK=0`` passed although YAML refuses both (review
        server-14). Sub-models are re-validated from their fields, and each
        top-level field against its own declared constraints; this never
        re-enters this validator.
        """
        errors: list[str] = []
        for name, info in type(self).model_fields.items():
            value = getattr(self, name)
            try:
                if isinstance(value, BaseModel):
                    type(value).model_validate(value.model_dump())
                elif info.metadata:  # a bounded scalar such as port
                    bounded: Any = Annotated[info.annotation, *info.metadata]
                    TypeAdapter(bounded).validate_python(value)
            except PydanticValidationError as exc:
                for err in exc.errors():
                    loc = ".".join(str(part) for part in (name, *err["loc"]))
                    errors.append(f"{loc}: {err['msg']}")
        if errors:
            raise ValueError(
                "server config from the environment is out of range: " + "; ".join(errors)
            )

    @model_validator(mode="after")
    def _refuse_unconfirmed_public_insecure(self) -> "ServerConfig":
        """ADR-0184: runs after env overrides (validators run in definition order)."""
        check_insecure_bind(self)
        return self

    @property
    def scim_active(self) -> bool:
        """SCIM is live only when explicitly enabled AND a token is configured."""
        return bool(self.scim.enabled and self.scim_token)


#: A test or caller sets this to move the default; ``None`` means "ask when needed".
_DEFAULT_CONFIG_PATH: Path | None = None


def default_config_path() -> Path:
    """The server config file read when none is named, resolved when asked."""
    if _DEFAULT_CONFIG_PATH is not None:
        return _DEFAULT_CONFIG_PATH
    from novafabric._paths import user_config_dir

    return user_config_dir() / "server.yaml"


class ServerConfigFileError(ValueError):
    """An explicitly named server config file cannot be used.

    Raised by :func:`load_config` with ``strict=True`` when the path is missing,
    not a regular file, unreadable, not YAML, or not a YAML mapping. The message
    never quotes the file: a broken line may hold a secret.
    """


#: Keys that must come from the environment, never from YAML.
_YAML_SECRET_KEYS = ("postgres_dsn", "offline_key_path", "scim_token", "local_token")


def _yaml_error_location(exc: yaml.YAMLError) -> str:
    """``line N, column M`` for a YAML error, without the snippet PyYAML quotes."""
    mark = getattr(exc, "problem_mark", None) or getattr(exc, "context_mark", None)
    line = getattr(mark, "line", None)
    column = getattr(mark, "column", None)
    if isinstance(line, int) and isinstance(column, int):
        return f" at line {line + 1}, column {column + 1}"
    return ""


def _load_explicit_file(path: Path) -> tuple[dict[str, Any], str]:
    """*path* as a YAML mapping and its text, or raise :class:`ServerConfigFileError`."""
    if not path.is_file():
        raise ServerConfigFileError(
            f"server config {path} does not exist or is not a regular file"
        )
    try:
        text = _bounded_read.read_regular_text(path)
    except OSError as exc:
        reason = exc.strerror or type(exc).__name__
        raise ServerConfigFileError(f"server config {path} is not readable ({reason})") from exc
    try:
        raw = _bounded_yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ServerConfigFileError(
            f"server config {path} is not valid YAML "
            f"({type(exc).__name__}{_yaml_error_location(exc)})"
        ) from exc
    if raw is None:
        return {}, text
    if not isinstance(raw, dict):
        raise _not_a_mapping(path, raw)
    return raw, text


def _not_a_mapping(path: Path, raw: object) -> ServerConfigFileError:
    return ServerConfigFileError(
        f"server config {path} must be a YAML mapping of server keys, not {type(raw).__name__}"
    )


def _model_in(annotation: Any) -> tuple[str, type[BaseModel]] | None:
    """How a field's annotation holds a model: ``("model"|"dict"|"list", Model)``, else None.

    Understands ``Model``, ``Model | None``, ``dict[str, Model]`` and ``list[Model]``
    (each optionally ``| None``) — the shapes the server config uses.
    """
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return "model", annotation
    origin = typing.get_origin(annotation)
    args = typing.get_args(annotation)
    if origin in (typing.Union, types.UnionType):
        found = [shape for arg in args if (shape := _model_in(arg)) is not None]
        return found[0] if len(found) == 1 else None
    if origin is dict and len(args) == 2:
        inner = _model_in(args[1])
        return ("dict", inner[1]) if inner is not None and inner[0] == "model" else None
    if origin is list and len(args) == 1:
        inner = _model_in(args[0])
        return ("list", inner[1]) if inner is not None and inner[0] == "model" else None
    return None


def _unknown_keys(raw: Mapping[Any, Any], model: type[BaseModel], prefix: str) -> list[str]:
    known: dict[str, Any] = {}
    for name, info in model.model_fields.items():
        known[name] = info.annotation
        if info.alias:
            known[info.alias] = info.annotation
    found: list[str] = []
    for key, value in raw.items():
        path = f"{prefix}{key}"
        if key not in known:
            found.append(path)
            continue
        shape = _model_in(known[key])
        if shape is None:
            continue
        kind, sub = shape
        if kind == "model" and isinstance(value, Mapping):
            found.extend(_unknown_keys(value, sub, f"{path}."))
        elif kind == "dict" and isinstance(value, Mapping):
            for name, item in value.items():
                if isinstance(item, Mapping):
                    found.extend(_unknown_keys(item, sub, f"{path}.{name}."))
        elif kind == "list" and isinstance(value, list):
            for index, item in enumerate(value):
                if isinstance(item, Mapping):
                    found.extend(_unknown_keys(item, sub, f"{path}[{index}]."))
    return found


def unknown_config_keys(raw: Mapping[Any, Any]) -> list[str]:
    """Dotted paths of every key in *raw* that no :class:`ServerConfig` field reads, sorted.

    The config models ignore unknown keys, so a misspelt key (``rate_limit:``,
    ``oidc.issuer_ur``) silently leaves its setting at the default. This names them
    so the loader can warn; it never returns a value, only the key path. Keys that
    must come from the environment (:data:`_YAML_SECRET_KEYS`) are reported
    separately by :func:`yaml_secret_keys`, not here.
    """
    body = {k: v for k, v in raw.items() if k not in _YAML_SECRET_KEYS}
    return sorted(_unknown_keys(body, ServerConfig, ""))


def yaml_secret_keys(raw: Mapping[Any, Any]) -> list[str]:
    """Top-level keys in *raw* that the loader drops because they must come from the env."""
    return sorted(k for k in _YAML_SECRET_KEYS if k in raw)


#: Blocks where an unknown key is refused: ignoring one leaves a protection off.
_STRICT_BLOCKS = ("tls", "step_up", "api_keys")


def refused_config_keys(raw: Mapping[Any, Any]) -> list[str]:
    """One line for each unknown key that must be spelt right: any key inside a
    strict block, and a top-level near-miss of the block's own name."""
    refused: list[str] = []
    for path in unknown_config_keys(raw):
        block, _, key = path.partition(".")
        if not key:
            near = next((name for name in _STRICT_BLOCKS if near_miss(block, name)), None)
            if near:
                refused.append(f"{path} (did you mean {near}?)")
            continue
        if block not in _STRICT_BLOCKS:
            continue
        model = _model_in(ServerConfig.model_fields[block].annotation)
        assert model is not None  # every strict block is a model
        closest = difflib.get_close_matches(key, list(model[1].model_fields), 1, 0)[0]
        refused.append(f"{path} (did you mean {block}.{closest}?)")
    return refused


def repeated_config_keys(text: str) -> list[str]:
    """Dotted paths of the keys *text* holds twice; YAML keeps only the last value."""
    loader = _bounded_yaml.BoundedSafeLoader(text)
    try:
        return sorted(duplicate_yaml_keys(loader.get_single_node()))
    finally:
        loader.dispose()


def _check_repeated(source: Path, text: str) -> None:
    """Refuse a repeated security block or key; warn about any other repeated key."""
    repeated = repeated_config_keys(text)
    strict = [path for path in repeated if path.partition(".")[0] in _STRICT_BLOCKS]
    if strict:
        raise ServerConfigFileError(
            f"server config {source}: key(s) given more than once, and only the last one "
            f"counts: {', '.join(strict)}"
        )
    if repeated:
        logger.warning(
            "server config %s: key(s) given more than once, and only the last one counts: %s",
            source,
            ", ".join(repeated),
            extra={"config_path": str(source), "repeated_keys": repeated},
        )


def _warn_ignored(source: Path, raw: Mapping[Any, Any]) -> None:
    unknown = unknown_config_keys(raw)
    if unknown:
        logger.warning(
            "server config %s: %d unknown key(s) ignored, so their settings stay at the "
            "default: %s. Check the spelling against docs/ops/server-admin-guide.md; a "
            "future release may refuse unknown keys.",
            source,
            len(unknown),
            ", ".join(unknown),
            extra={"config_path": str(source), "unknown_keys": unknown},
        )
    secret_keys = yaml_secret_keys(raw)
    if secret_keys:
        logger.warning(
            "server config %s: %s ignored; these values are read from the environment "
            "only, never from YAML.",
            source,
            ", ".join(secret_keys),
            extra={"config_path": str(source), "ignored_secret_keys": secret_keys},
        )


def load_config(config_path: Path | None = None, *, strict: bool = False) -> ServerConfig:
    """Load ServerConfig from a YAML file (or the default path) plus env overrides.

    With ``strict=True`` and an explicit *config_path*, a path that is missing,
    unreadable, malformed YAML, or not a mapping raises
    :class:`ServerConfigFileError` instead of silently falling back to the
    built-in defaults. Every ``nova server`` command that reads ``--config``
    (``start``, ``saml-metadata``, ``revoke-role``, ``usage``, ``scim-map-group
    --list``) passes ``strict=True``, as do ``--workers`` processes; only
    ``scim-map-group`` without ``--list`` edits the file and creates it when
    absent. Without an explicit path the default
    location is optional either way: a missing default file means defaults plus
    environment, unchanged.

    An unknown key under ``tls``, ``step_up`` or ``api_keys``, a near-miss of
    one of those names, or one of those blocks given twice, raises
    :class:`ServerConfigFileError`. Other keys no config field reads, and secret
    keys that must come from the environment, are logged as a warning naming each
    key path (never a value): see :func:`unknown_config_keys`. They are still
    ignored, as before.
    """
    if strict and config_path is not None:
        path = config_path
        raw: Any
        raw, text = _load_explicit_file(config_path)
    else:
        path = config_path or default_config_path()
        if not path.exists():
            return ServerConfig()
        try:
            text = _bounded_read.read_regular_text(path)
        except (
            IsADirectoryError,
            _bounded_read.NotRegularFileError,
            _bounded_read.FileTooLargeError,
        ) as exc:
            raise ServerConfigFileError(
                f"server config {path} is not readable ({exc.strerror})"
            ) from exc
        loaded = _bounded_yaml.safe_load(text)
        raw = {} if loaded is None else loaded
        if not isinstance(raw, dict):
            raise _not_a_mapping(path, raw)
    _check_repeated(path, text)
    # Warn, do not refuse: an unknown key is ignored today and refusing it now
    # would stop servers whose files carry a stray key (review server item 1).
    if refused := refused_config_keys(raw):
        raise ServerConfigFileError(
            f"server config {path}: unknown key(s): {', '.join(refused)}"
        )
    _warn_ignored(path, raw)
    # Strip secret keys that must not come from YAML
    for secret_key in _YAML_SECRET_KEYS:
        raw.pop(secret_key, None)
    config = ServerConfig.model_validate(raw)
    # An empty file declares nothing to protect and still equals the defaults.
    config._source_path = path if raw else None
    return config
