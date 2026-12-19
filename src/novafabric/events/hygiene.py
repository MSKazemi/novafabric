"""Payload hygiene: scan-before-emit secret redaction (ADR-0137 D5).

Every event record passes through the same secret-scanner rule pack the
capsule scanner uses before it leaves the process (log, webhook). A hit is
masked in place; the event is still emitted with the offending value
sanitized.
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlsplit

from novafabric.capture.secrets import redact_secrets_in_text

# A labeled content digest ("sha256:<hex>") is a ref, not a credential —
# exempt it so digests are never mangled by hex-string credential rules.
_DIGEST_RE = re.compile(r"^(sha256|sha384|sha512|blake3):[0-9a-fA-F]+\Z")


def _sanitize_value(value: Any) -> Any:
    if isinstance(value, str):
        if _DIGEST_RE.match(value):
            return value
        return redact_secrets_in_text(value)
    if isinstance(value, dict):
        return {k: _sanitize_value(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_sanitize_value(v) for v in value]
    return value


def sanitize_record(record: dict[str, Any]) -> dict[str, Any]:
    """Return a copy of the event record with every string value secret-scanned."""
    return {k: _sanitize_value(v) for k, v in record.items()}


#: Payload keys kept on this host only — the local ``events.jsonl`` and the
#: audit log, which the token-protected local dashboard reads — and stripped
#: from every record sent to an outbound sink (webhooks, alert endpoints).
#: ``capsule_dir`` is an absolute local path and can reveal a home directory and
#: user name (issue #276); outbound receivers still get the seal's capsule id.
#: ``target_path`` is the same kind of path for ``ops.backup.failed``; outbound
#: receivers get the target's final component in ``target``.
LOCAL_ONLY_PAYLOAD_KEYS = frozenset({"capsule_dir", "target_path"})


def strip_local_only(record: dict[str, Any]) -> dict[str, Any]:
    """*record* without :data:`LOCAL_ONLY_PAYLOAD_KEYS` in its payload.

    Returns *record* itself when there is nothing to strip, else a copy; apply
    it **before** signing, so a signature covers exactly what is sent.
    """
    payload = record.get("payload")
    if not isinstance(payload, dict) or not LOCAL_ONLY_PAYLOAD_KEYS.intersection(payload):
        return record
    kept = {k: v for k, v in payload.items() if k not in LOCAL_ONLY_PAYLOAD_KEYS}
    return {**record, "payload": kept}


def redact_url(url: str) -> str:
    """``scheme://host[:port]`` plus ``/…`` when there was more — never the path or query.

    A webhook URL is often the credential itself: a Slack incoming webhook is
    ``https://hooks.slack.com/services/T…/B…/<secret>``, and Discord and Teams
    URLs carry their token the same way (review misc-2-04). The host is kept so
    an operator can still tell which endpoint failed; userinfo is dropped too.
    """
    try:
        parts = urlsplit(url)
        host, port = parts.hostname, parts.port
    except ValueError:
        return "<webhook url>"
    if not parts.scheme or not host:
        return "<webhook url>"
    if ":" in host:  # an IPv6 literal: urlsplit drops the brackets, put them back
        host = f"[{host}]"
    shown = f"{parts.scheme}://{host}" + (f":{port}" if port else "")
    if parts.path not in ("", "/") or parts.query or parts.fragment:
        shown += "/…"
    return shown


#: A URL in free text: a scheme, ``://``, then everything up to whitespace. It
#: does not stop at a quote: a URL may hold an unencoded ``'`` (httpx leaves one
#: in a path or query), and stopping there would leave the rest of it in the
#: text. The scheme is length-bounded, so the scan is linear in the text.
_URL_IN_TEXT_RE = re.compile(r"[A-Za-z][A-Za-z0-9+.\-]{0,31}://\S+")

#: Closing delimiters kept after a replaced URL when the same opener precedes it.
_CLOSERS = {"'": "'", '"': '"', "<": ">", "(": ")", "[": "]"}


def scrub_url(text: str, url: str) -> str:
    """*text* with every spelling of *url* replaced by :func:`redact_url`.

    HTTP client errors embed the request URL (httpx: ``… for url '<url>'``), in
    the configured spelling or re-encoded (percent-encoding, a lower-cased or
    IDNA host) and with any ``user:password@`` part kept. Three passes, each
    matching case-insensitively where it compares text:

    1. the configured URL itself;
    2. any URL left in *text* on the same host, whole, up to the next
       whitespace (not up to a quote: a path or query may hold one);
    3. the path and query on their own.

    The full URL goes first so a later pass never splits it, and the
    path-only pass goes last so it cannot cut a re-encoded URL in two before
    pass 2 sees it. The result is also run through the secret scanner.
    """
    shown = redact_url(url)
    try:
        parts = urlsplit(url)
        host = parts.hostname
    except ValueError:
        parts, host = None, None
    hosts = {host} if host else set()
    if host:
        try:
            hosts.add(host.encode("idna").decode("ascii"))
        except UnicodeError:
            pass

    def _literal(haystack: str, needle: str) -> str:
        if not needle:
            return haystack
        return re.sub(re.escape(needle), lambda _m: shown, haystack, flags=re.IGNORECASE)

    def _same_host(match: re.Match[str]) -> str:
        found = match.group(0)
        try:
            found_host = urlsplit(found).hostname
        except ValueError:
            found_host = None
        lowered = found.lower()
        if found_host not in hosts and not (
            found_host is None and any(h in lowered for h in hosts)
        ):
            return found
        opener = match.string[match.start() - 1] if match.start() else ""
        closer = _CLOSERS.get(opener)
        return shown + closer if closer and found.endswith(closer) else shown

    text = _literal(text, url)
    if hosts:
        text = _URL_IN_TEXT_RE.sub(_same_host, text)
    if parts is not None:
        tail = parts.path + (f"?{parts.query}" if parts.query else "")
        if len(tail) > 1:
            for needle in [tail, parts.path] if parts.query else [tail]:
                # Not inside an earlier replacement: a short path such as
                # "/hook" also occurs in "https://hooks.example.com/…".
                text = shown.join(_literal(piece, needle) for piece in text.split(shown))
    return redact_secrets_in_text(text)


#: Delivery errors stored before they were composed by the sink: an HTTP client's
#: own message, which quotes the URL and text chosen by the receiver.
_STORED_STATUS_RE = re.compile(
    r"^(?:(?:Informational|Success|Redirect) response|(?:Client|Server) error) '(\d{3})"
)
_STORED_PROXY_RE = re.compile(r"^(\d{3}) ")
#: A bytes literal (a broken reply is quoted as one). Not the host in "'b'".
_STORED_BYTES_RE = re.compile(r"""(?:bytearray\(|(?<![\w'"]))b['"].*""")
#: ``got '<url>'`` in a refusal. Greedy: the URL may hold spaces and quotes.
_STORED_REFUSED_RE = re.compile(r"""\bgot (['"])(.*)\1""")


def _shown_in_text(match: re.Match[str]) -> str:
    found = match.group()
    opener = match.string[match.start() - 1] if match.start() else ""
    closer = _CLOSERS.get(opener)
    if closer and found.endswith(closer):
        return redact_url(found[: -len(closer)]) + closer
    return redact_url(found)


def sanitize_stored_error(text: str) -> str:
    """A stored delivery error, made safe to serve.

    For rows written by an earlier version; an error composed by the current
    sink comes back unchanged.
    """
    text = text.split("\n", 1)[0]
    status = _STORED_STATUS_RE.match(text) or _STORED_PROXY_RE.match(text)
    if status:
        return f"HTTP {status.group(1)}"
    if text.startswith("Invalid URL in location header"):
        return "RemoteProtocolError"
    text = _STORED_BYTES_RE.sub("…", text)
    text = _STORED_REFUSED_RE.sub(lambda m: f"got {m[1]}{redact_url(m[2])}{m[1]}", text)
    return redact_secrets_in_text(_URL_IN_TEXT_RE.sub(_shown_in_text, text))
