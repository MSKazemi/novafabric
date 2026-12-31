"""Which server settings a support bundle shows, and how (ADR-0187 D3).

The server config is allow-listed field by field: :data:`CONFIG_FIELDS` mirrors
``ServerConfig``, and each entry says what may be shown of that field. A key that
is not listed is counted, never copied — its name can be as private as its value
(an e-mail address written one level too high). A value that is not what its
field takes is shown as ``[SET]``.

``host`` and the two SAML attribute names (``saml.subject_attribute`` and
``saml.attribute_role_map.attribute``) are shown as written: they are what a
listen or a login problem is diagnosed from.

This module does not import the server stack (it needs the ``server`` extra);
a test fails when a ``ServerConfig`` field has no entry here.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any, Final
from urllib.parse import urlsplit

from novafabric.support_bundle._redact import REDACTED, redact_line

__all__ = ["CONFIG_FIELDS", "SET_PLACEHOLDER", "UNKNOWN_KEYS_FIELD", "project_config"]

#: Shown for a setting that is set but whose value the bundle does not carry.
SET_PLACEHOLDER: Final = "[SET]"

#: Top-level entry that counts the keys left out because nothing lists them.
UNKNOWN_KEYS_FIELD: Final = "unknown_keys_omitted"

_Rule = Callable[[Any], Any]

_HOST_RE = re.compile(r"[A-Za-z0-9.\-_:]{1,253}")
_NAME_RE = re.compile(r"[A-Za-z][A-Za-z0-9_.:/\-]{0,127}")
#: A path may name a user (the identity scrub handles that), never an address.
_PATH_RE = re.compile(r"[^\r\n@]{1,1024}")
#: ``ALLOWED_SAML_ROLES``; a test keeps the two equal.
_ROLES = frozenset({"admin", "approver", "auditor", "promoter", "reader", "writer"})


def _flag(value: Any) -> Any:
    return value if isinstance(value, bool) else SET_PLACEHOLDER


def _number(value: Any) -> Any:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return value
    return SET_PLACEHOLDER


def _one_of(*allowed: str) -> _Rule:
    return lambda value: value if value in allowed else SET_PLACEHOLDER


def _matching(pattern: re.Pattern[str]) -> _Rule:
    def rule(value: Any) -> Any:
        if isinstance(value, str) and pattern.fullmatch(value):
            return redact_line(value)
        return SET_PLACEHOLDER

    return rule


def _host_as_written(netloc: str) -> str:
    """The host of *netloc*. Not ``SplitResult.hostname``, which lowercases it."""
    hostinfo = netloc.rpartition("@")[2]
    if "[" in hostinfo:
        return hostinfo.partition("[")[2].partition("]")[0]
    return hostinfo.partition(":")[0]


def _url(value: Any) -> Any:
    """Scheme, host and port: enough to see where the server points."""
    if not isinstance(value, str):
        return SET_PLACEHOLDER
    try:
        parts = urlsplit(value)
        host, port = _host_as_written(parts.netloc), parts.port
    except ValueError:
        return SET_PLACEHOLDER
    # An unescaped "/", "?" or "#" in a user name or token ends the netloc early, and
    # what reads as the host is then the start of the credential.
    if "@" in parts.path + parts.query + parts.fragment:
        return SET_PLACEHOLDER
    if parts.scheme not in ("http", "https") or not host or not _HOST_RE.fullmatch(host):
        return SET_PLACEHOLDER
    where = f"[{host}]" if ":" in host else host
    if port is not None:
        where = f"{where}:{port}"
    rest = parts.path not in ("", "/") or parts.query or parts.fragment
    return f"{parts.scheme}://{where}" + ("/[OMITTED]" if rest else "")


def _text(value: Any) -> Any:
    return "" if value == "" else SET_PLACEHOLDER


def _secret(value: Any) -> Any:
    return REDACTED


def _entries(value: Any) -> Any:
    """A mapping whose keys are the operator's own names: only how many."""
    if isinstance(value, (dict, list)):
        return f"[{len(value)} entries]"
    return SET_PLACEHOLDER


def _role_list(value: Any) -> Any:
    if isinstance(value, list) and all(isinstance(v, str) and v in _ROLES for v in value):
        return value
    return SET_PLACEHOLDER


_path = _matching(_PATH_RE)
_name = _matching(_NAME_RE)

_LIMIT_CLASS: dict[str, Any] = {"rate": _number, "burst": _number}

#: One rule per ``ServerConfig`` field; a nested block is a nested dict.
CONFIG_FIELDS: Final[dict[str, Any]] = {
    "host": _matching(_HOST_RE),
    "port": _number,
    "backend": _one_of("sqlite", "postgres"),
    "db_path": _path,
    "oidc": {"issuer_url": _url, "audience": _text},
    "saml": {
        "enabled": _flag,
        "sp_entity_id": _text,
        "acs_url": _url,
        "sp_cert_path": _path,
        "sp_key_path": _text,
        "idp": {
            "entity_id": _text,
            "sso_url": _url,
            "slo_url": _url,
            "x509_cert_path": _path,
            "metadata_path": _path,
        },
        "attribute_role_map": {
            "attribute": _name,
            "mapping": _entries,
            "default_roles": _role_list,
        },
        "subject_attribute": _name,
        "allow_idp_initiated": _flag,
        "clock_skew_seconds": _number,
        "slo": {"enabled": _flag, "slo_acs_url": _url},
        "experimental_acs_enabled": _flag,
    },
    "scim": {"enabled": _flag, "group_role_map": _entries},
    "observability": {
        "metrics_exempt": _flag,
        "self_tracing": _flag,
        "self_tracing_endpoint": _url,
    },
    "rate_limits": {
        "enabled": _flag,
        "ingest": _LIMIT_CLASS,
        "read": _LIMIT_CLASS,
        "admin": _LIMIT_CLASS,
        "quota": {
            "max_capsules_soft": _number,
            "max_capsules_hard": _number,
            "max_bytes_soft": _number,
            "max_bytes_hard": _number,
            "workspaces": _entries,
            "orgs": _entries,
        },
        "audit_threshold_rejections": _number,
        "audit_window_seconds": _number,
    },
    "ingest": {
        "max_upload_bytes": _number,
        "max_inflight_upload_bytes": _number,
        "spool_chunk_bytes": _number,
        "zip_max_entries": _number,
        "zip_max_uncompressed_bytes": _number,
        "zip_max_ratio": _number,
        "max_concurrent_unpack": _number,
    },
    "max_body_bytes": _number,
    "max_inflight_body_bytes": _number,
    "bulk": {"max_items": _number},
    "usage": {
        "metering_enabled": _flag,
        "flush_interval_s": _number,
        "accumulator_max_entries": _number,
        "rollup_retention_months": _number,
        "ledger_retention_months": _number,
    },
    "api_keys": {"enforce_workspace_binding": _flag},
    "replays": {"allow_mocked": _flag, "max_concurrent": _number},
    "pagination": {"legacy_offset_cursors": _flag},
    "webhooks": {
        "enabled": _flag,
        "queue_max": _number,
        "max_attempts": _number,
        "timeout_s": _number,
        "delivery_retention_days": _number,
        "delivery_retention_rows": _number,
        "allow_insecure_url": _flag,
        "allow_internal_targets": _flag,
    },
    "step_up": {"enabled": _flag, "max_age_seconds": _number},
    "tls": {"enabled": _flag, "cert_path": _path, "key_path": _text},
    "insecure_no_auth": _flag,
    "i_know_this_is_public": _flag,
    "demo_device_grant": _flag,
    "capsule_store": {
        "backend": _one_of("filesystem", "s3"),
        "bucket": _text,
        "prefix": _text,
        "endpoint_url": _url,
        "allow_insecure_endpoint": _flag,
        "require_object_lock": _flag,
        "max_concurrent_downloads": _number,
    },
    "i_accept_shared_capsule_store": _flag,
    "postgres_dsn": _secret,
    "offline_key_path": _secret,
    "scim_token": _secret,
    "local_token": _secret,
}


def project_config(raw: dict[Any, Any]) -> dict[str, Any]:
    """The listed settings of *raw*, each as its rule shows it, plus a count of the rest."""
    unknown = 0

    def walk(block: dict[Any, Any], rules: dict[str, Any]) -> dict[str, Any]:
        nonlocal unknown
        shown: dict[str, Any] = {}
        for key, value in block.items():
            rule = rules.get(key) if isinstance(key, str) else None
            if rule is None:
                unknown += 1
            elif value is None:
                shown[key] = None
            elif not isinstance(rule, dict):
                shown[key] = rule(value)
            elif isinstance(value, dict):
                shown[key] = walk(value, rule)
            else:
                shown[key] = SET_PLACEHOLDER
        return shown

    projected = walk(raw, CONFIG_FIELDS)
    if unknown:
        projected[UNKNOWN_KEYS_FIELD] = unknown
    return projected
