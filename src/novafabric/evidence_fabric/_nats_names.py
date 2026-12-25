"""Default NATS JetStream names for the evidence stream.

One place for the names every evidence-stream client defaults to, so the
producer and the consumers cannot drift apart again. The Go spool forwarder
(``collector/cmd/novafabric-spool-forwarder``) waits for the acknowledgement of
:data:`DEFAULT_EVIDENCE_STREAM` and publishes on
``nova.evidence.<run_id>``; ``nova collector rebuild``
(:class:`~novafabric.evidence_fabric.rebuild.OffsetReplayRebuilder`) and
:class:`~novafabric.evidence_fabric.nats_consumer.NATSJetStreamConsumer`
read it. ``tests/evidence_fabric/test_evidence_stream_name.py`` pins the Go
default to this value.

The UPPER_SNAKE form follows the stream names in ADR-0061 (``NOVA_CAPSULES``,
``NOVA_LINEAGE``). ``NOVA_NATS_STREAM`` / ``--stream`` still override it.

A consumer whose stream does not exist fails with
:func:`stream_not_found_message` (never a silent fallback to another stream).
"""

from __future__ import annotations

import asyncio
import logging
import socket
import ssl
from typing import Any

logger = logging.getLogger(__name__)

#: JetStream stream holding evidence events (the spool forwarder's default).
DEFAULT_EVIDENCE_STREAM = "NOVA_EVIDENCE"

#: Subject filter covering every run's evidence subject ``nova.evidence.<run_id>``.
DEFAULT_EVIDENCE_SUBJECT = "nova.evidence.>"


def stream_not_found_message(stream: str, detail: str | None = None) -> str:
    """The one error every evidence consumer gives when JetStream has no *stream*.

    Names the stream, the variable that chooses it and the default, and the
    migration for a deployment that created the stream under the old consumer
    default by hand. *detail* is the server's own description, when it gave one.
    """
    server = f" (server: {detail})" if detail else ""
    return (
        f"JetStream stream {stream!r} does not exist on the NATS server{server}. "
        "The evidence consumers read the stream named by NOVA_NATS_STREAM "
        f"(default {DEFAULT_EVIDENCE_STREAM}, the spool forwarder's default) "
        "and never fall back to another one. If you created the stream yourself "
        "under the old consumer default, set "
        "NOVA_NATS_STREAM=nova-evidence; otherwise create the stream with that name, "
        "or on a single NATS server start the spool forwarder with --create-stream."
    )


async def log_nats_error(exc: Exception) -> None:
    """``error_cb`` for nats-py, whose default logs a traceback per failed attempt.

    Only the class name: the message of a connect error can name the server URL.
    """
    logger.warning("NATS error: %s", type(exc).__name__)


class UnusableNatsUrlError(RuntimeError):
    """The NATS URL cannot lead to a server, however often it is tried."""


class NatsCertificateError(UnusableNatsUrlError):
    """The server's TLS certificate failed verification, so no connection was made."""


#: ``getaddrinfo`` answers that mean "no such name". ``EAI_AGAIN`` is not one: the name
#: server did not answer, and may later.
_NO_SUCH_NAME = {socket.EAI_NONAME, getattr(socket, "EAI_NODATA", socket.EAI_NONAME)}


def unusable_url_reason(exc: BaseException) -> str | None:
    """Why the URL behind a failed connection attempt can never work, else ``None``.

    A refused or timed-out attempt is not such a case: the broker may still be starting.
    The reason does not quote *exc*, whose message can name the URL and its password.
    """
    for err in (exc, exc.__cause__):  # the WebSocket client wraps the name error
        if isinstance(err, socket.gaierror) and err.errno in _NO_SUCH_NAME:
            return "its host name does not exist"
        # IDNA: an empty or too long label, not UTF-8. A failed certificate check is a
        # ValueError too, but also an OSError, as no error about a name is.
        if isinstance(err, ValueError) and not isinstance(err, OSError):
            return "it does not hold a usable host name"
        if isinstance(err, ImportError):
            return "a WebSocket URL (ws://, wss://) needs the aiohttp package"
    return None


def _is_certificate_error(exc: BaseException) -> bool:
    return any(
        isinstance(err, ssl.SSLCertVerificationError) for err in (exc, exc.__cause__)
    )


async def connect_for_command(
    url: str, *, setting: str = "--nats-url or NOVA_NATS_URL", **options: Any
) -> Any:
    """``nats.connect`` for a command a person runs: an unusable *url* ends it at once.

    nats-py applies its reconnect settings (by default 60 retries, 2 s apart) to the first
    connection too. Raising from the error callback ends that wait; once connected the
    callback only logs, so a lost connection is reconnected as *options* or nats-py say.

    A server names the others of its cluster once it is reached. When the connection then
    fails, nats-py tries those too, and a name of theirs that cannot be looked up says
    nothing about *url*: after an attempt that got past the lookup, names are retried.

    Raises:
        UnusableNatsUrlError: *url* can never lead to a server; *setting* is what to check.
        NatsCertificateError: a server's certificate could not be verified.
    """
    import nats  # noqa: PLC0415

    connected = False
    name_found = False

    async def on_error(exc: Exception) -> None:
        nonlocal name_found
        if not connected:
            if _is_certificate_error(exc):
                raise NatsCertificateError(
                    "cannot connect to NATS: the server's TLS certificate could not be "
                    "verified. Check the certificate and the CA certificates trusted here."
                ) from exc
            if not name_found and (reason := unusable_url_reason(exc)) is not None:
                raise UnusableNatsUrlError(
                    f"cannot use the NATS URL: {reason}. Check {setting}."
                ) from exc
            # A timeout or a name server's "try again" may be the lookup itself.
            if not isinstance(exc, (socket.gaierror, TimeoutError, asyncio.TimeoutError)):
                name_found = True
        await log_nats_error(exc)

    connection = await nats.connect(url, error_cb=on_error, **options)
    connected = True
    return connection


class EvidenceStreamNotFoundError(RuntimeError):
    """The configured evidence JetStream stream does not exist on the server."""

    def __init__(self, stream: str, detail: str | None = None) -> None:
        super().__init__(stream_not_found_message(stream, detail))
        self.stream = stream
