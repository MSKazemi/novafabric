"""Optional Rekor transparency log client.

Publish DSSE envelopes to a Rekor instance when NOVA_REKOR_URL is set.
If NOVA_REKOR_URL is not set, all functions are no-ops.
With NOVA_CAPTURE_LEVEL=air_gapped it publishes only to a URL that plainly names a
host outside the public Sigstore services.
Network errors are logged as warnings and do NOT raise — Rekor is additive.
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import logging
import os
import re
from typing import Any

from novafabric.policies.capture_level import unrecognised_level_error
from novafabric.proxy._url import error_without_url, request_not_logged

# Third private copy of the base64 decoder, now consolidated: the payload hash
# published to Rekor is computed from it, so a decoder that drifts from the
# encoder writes a wrong hash into a transparency log.
from novafabric.trust.novaseal.envelope import _b64_decode as _decode_b64url
from novafabric.trust.novaseal.sigstore_signer import air_gapped

logger = logging.getLogger(__name__)

REKOR_ENTRY_KIND = "dsse"
REKOR_ENTRY_API_VERSION = "0.0.1"

#: The variable that turns publishing on.
REKOR_URL_ENV = "NOVA_REKOR_URL"

#: The public Sigstore services, production and staging, subdomains included.
PUBLIC_SIGSTORE_DOMAINS = ("sigstore.dev", "sigstage.dev")

_HOST_NAME = re.compile(r"[a-z0-9_-]+(\.[a-z0-9_-]+)*")


def _names_a_private_host(url: str) -> bool:
    """True only if *url* is plainly http(s) to a host outside public Sigstore.

    Anything unclear is False. It reads the name only: an address or a DNS alias
    that leads to a public service is not seen.
    """
    if "\\" in url or any(c.isspace() or not c.isprintable() for c in url):
        return False
    try:
        import httpx  # noqa: PLC0415

        parsed = httpx.URL(url)  # the parser that sends the request
        port = parsed.port
        host = parsed.raw_host.decode("ascii").lower().rstrip(".")
        if ":" in host:
            ipaddress.ip_address(host)
        elif not _HOST_NAME.fullmatch(host):
            return False
    except Exception:  # noqa: BLE001 - whatever cannot be parsed is refused
        return False
    if parsed.scheme not in ("http", "https") or (port is not None and not 0 < port <= 65535):
        return False
    return not any(host == d or host.endswith(f".{d}") for d in PUBLIC_SIGSTORE_DOMAINS)


def tsa_refusal(url: str) -> str | None:
    """Why the timestamp authority at *url* is not contacted, or None if it is.

    Only public Sigstore's (and an unclear URL) is refused: air_gapped is not a
    network block, and any other TSA you configured is still asked.
    """
    if not air_gapped() or _names_a_private_host(url):
        return None
    return (
        f"{unrecognised_level_error() or 'NOVA_CAPTURE_LEVEL=air_gapped'}: the TSA URL does not "
        "plainly name a host outside the public Sigstore services, so it is not contacted"
    )


def publish_refusal() -> str | None:
    """Why the configured Rekor URL is refused, or None if it is not."""
    url = os.environ.get(REKOR_URL_ENV)
    if not url:
        return None
    unrecognised = unrecognised_level_error()
    if unrecognised is not None:
        return unrecognised  # a private Rekor is refused too
    if not air_gapped() or _names_a_private_host(url):
        return None
    # The URL itself is not repeated: it may carry a password.
    return (
        "NOVA_CAPTURE_LEVEL=air_gapped and NOVA_REKOR_URL does not plainly name a Rekor "
        "outside the public Sigstore services"
    )


def rekor_configured() -> bool:
    """True when :func:`maybe_publish` will try to publish (``NOVA_REKOR_URL`` is set)."""
    return bool(os.environ.get(REKOR_URL_ENV))


def rekor_publish_failed(log_uuid: str | None) -> bool:
    """True when :func:`maybe_publish` returned None although publishing was configured.

    ``None`` means two different things: Rekor is not configured (nothing was
    tried), or it is and the publish failed (the reason is in the WARNING log).
    A caller must not report the second as the first.
    """
    return log_uuid is None and rekor_configured()


def maybe_publish(envelope_bytes: bytes, *, timeout_s: float = 10.0) -> str | None:
    """Publish *envelope_bytes* to Rekor if NOVA_REKOR_URL is set.

    Returns the Rekor log entry UUID (opaque string) on success, None otherwise.
    Never raises — caller must handle None as "not published", and tell a failed
    publish from an unconfigured one with :func:`rekor_publish_failed`.
    """
    rekor_url = os.environ.get(REKOR_URL_ENV)
    if not rekor_url:
        return None
    refusal = publish_refusal()
    if refusal:
        logger.warning("not published to Rekor: %s", refusal)
        return None

    try:
        import httpx  # noqa: PLC0415

        envelope: dict[str, Any] = json.loads(envelope_bytes)
        payload_b64 = envelope.get("payload", "")
        payload_bytes = _decode_b64url(payload_b64)
        payload_hash = hashlib.sha256(payload_bytes).hexdigest()

        # Rekor dsse entry format
        entry_body: dict[str, Any] = {
            "kind": REKOR_ENTRY_KIND,
            "apiVersion": REKOR_ENTRY_API_VERSION,
            "spec": {
                "signatures": envelope.get("signatures", []),
                "payloadHash": {
                    "algorithm": "sha256",
                    "value": payload_hash,
                },
            },
        }

        with request_not_logged():
            resp = httpx.post(
                f"{rekor_url.rstrip('/')}/api/v1/log/entries",
                json=entry_body,
                timeout=timeout_s,
            )
        if resp.status_code in (200, 201):
            data: dict[str, Any] = resp.json()
            if data:
                log_uuid = next(iter(data.keys()))
                logger.info("Rekor entry published: %s", log_uuid)
                return log_uuid
        # Not the body: the server chooses it, and it may echo the request URL.
        logger.warning("Rekor push rejected: HTTP %s", resp.status_code)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Rekor push error: %s", error_without_url(exc, rekor_url))
    return None
