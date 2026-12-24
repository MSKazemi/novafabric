# Copyright 2024 NovaFabric Contributors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""An A2A Agent Card extension that points at an Evidence Bundle — experimental.

An Agent Card is an agent's own description of itself. This optional, data-only
extension adds the digest of one Evidence Bundle, and optionally where to get it.
The entry is a **claim**: :func:`read_evidence_extension` returns what the card
says and never fetches or vouches for it. :func:`verify_evidence_claim` checks a
bundle the reader has obtained, under a signer key the reader already trusts.

The format is documented in ``docs/a2a-evidence-extension.md``.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

from novafabric._decode_error import without_document
from novafabric._json_depth import check_nesting
from novafabric.capture._credential_names import credential_name_in
from novafabric.capture.secrets import redact_secrets_in_text
from novafabric.envelopes.scitt import ScittError, _check_bundle
from novafabric.evidence.bundle_verify import BundleVerification

#: Identifies the extension; compared as a string, never fetched. A breaking change
#: to ``params`` needs a new URI (A2A specification, section 4.6.3).
EXTENSION_URI = "https://novafabric.ai/a2a/evidence/v0"

#: Bounds on an untrusted card.
MAX_CARD_BYTES = 1024 * 1024
MAX_EXTENSIONS = 256
MAX_URL_CHARS = 2048

_DESCRIPTION = (
    "Names a NovaFabric Evidence Bundle by digest. This is a claim: "
    "obtain the bundle and verify it with a signer key you already trust."
)
_DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
# A dotted DNS name. The last label starts with a letter, so no spelling of an
# IPv4 address (``127.0.0.1``, ``127.1``, ``127.0x1``) matches.
_HOST = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+[a-z][a-z0-9-]*[a-z0-9]")
# Names for private networks: reserved, or listed in RFC 6762 (appendix G), or withheld
# from the public DNS. Any other name may still resolve to a private address.
_LOCAL_SUFFIXES = (
    ".local", ".localhost", ".localdomain", ".internal", ".intranet", ".private",
    ".corp", ".home", ".home.arpa", ".lan",
)
_URL_CHARS = re.compile(r"[A-Za-z0-9\-._~:/\[\]@!$&'()*+,=%]+")
#: What can stand before the name in ``name=value``, once a URL is decoded.
_NAME_START = re.compile(r"[/;?&#,:]")
#: A URL that is still percent-encoded after this many rounds is refused, not read further.
_MAX_DECODE_ROUNDS = 5


class EvidenceExtensionError(ValueError):
    """The extension could not be built or read, or its claim does not hold."""


@dataclass(frozen=True)
class EvidenceClaim:
    """What a card says about its evidence. Unverified."""

    bundle_sha256: str
    bundle_url: str | None = None


def _holds_secret(text: str) -> bool:
    """True if *text* contains a known secret, or a value named like a credential."""
    named = (name for part in _NAME_START.split(text) for name in part.split("=")[:-1])
    return redact_secrets_in_text(text) != text or any(map(credential_name_in, named))


def _checked_url(url: object, digest: str) -> str:
    """*url* if it is a plain public https address; the errors never repeat it."""
    if not isinstance(url, str) or not 0 < len(url) <= MAX_URL_CHARS:
        raise EvidenceExtensionError(f"bundle_url must be text of 1 to {MAX_URL_CHARS} characters")
    # Also refuses ``?``, ``#`` and ``;``: a signed download link carries its credential there.
    if not _URL_CHARS.fullmatch(url):
        raise EvidenceExtensionError(
            "bundle_url must be a plain URL without a query, a fragment, a ';' "
            "or unescaped characters"
        )
    try:
        parts = urlsplit(url)
        host, _port = parts.hostname or "", parts.port  # an invalid port raises here
    except ValueError:
        raise EvidenceExtensionError("bundle_url is not a valid URL") from None
    if parts.scheme != "https":
        raise EvidenceExtensionError("bundle_url must use https")
    if "@" in parts.netloc:
        raise EvidenceExtensionError("bundle_url must not carry a user name or password")
    if not _HOST.fullmatch(host) or host.endswith(_LOCAL_SUFFIXES):
        raise EvidenceExtensionError("bundle_url must name a public DNS host")
    # A long hexadecimal string reads as a secret; this entry's own digest is not one.
    plain = url.replace(digest.removeprefix("sha256:"), "digest")
    for _ in range(_MAX_DECODE_ROUNDS):
        if _holds_secret(plain):
            raise EvidenceExtensionError("bundle_url contains what looks like a secret")
        encoded, plain = plain, unquote(plain)
        if plain == encoded:
            return url
    raise EvidenceExtensionError("bundle_url is percent-encoded too many times")


def build_evidence_extension(
    bundle_path: Path, *, bundle_url: str | None = None
) -> dict[str, Any]:
    """The ``AgentExtension`` object for one bundle, for ``capabilities.extensions``.

    The digest is computed from a bundle that passes its own verification recipe.
    Add the object before the card is signed: it changes the signed content.

    Raises:
        EvidenceExtensionError: the bundle does not verify, or *bundle_url* is not a
            plain public https address.
    """
    try:
        digest, _outcome = _check_bundle(Path(bundle_path))
    except ScittError as exc:
        raise EvidenceExtensionError(str(exc)) from exc
    params = {"bundle_sha256": digest}
    if bundle_url is not None:
        params["bundle_url"] = _checked_url(bundle_url, digest)
    # ``required`` is left out: false is its default, and A2A omits default values
    # from the canonical card (specification section 8.4.1).
    return {"uri": EXTENSION_URI, "description": _DESCRIPTION, "params": params}


def _unique_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise EvidenceExtensionError("the Agent Card repeats a member name")
    return result


def _object(value: object, name: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise EvidenceExtensionError(f"{name} is not a JSON object")
    return value


def read_evidence_extension(card: bytes) -> EvidenceClaim | None:
    """What the Agent Card in *card* claims, or ``None`` if it does not use the extension.

    The card is untrusted input: its size, nesting and number of extensions are
    bounded. The result is unverified, and nothing is fetched. Unknown ``params``
    are ignored.

    Raises:
        EvidenceExtensionError: the card, or this extension in it, is malformed.
    """
    if len(card) > MAX_CARD_BYTES:
        raise EvidenceExtensionError(f"the Agent Card is larger than {MAX_CARD_BYTES} bytes")
    try:
        document = json.loads(card.decode("utf-8"), object_pairs_hook=_unique_keys)
        check_nesting(document)
    except EvidenceExtensionError:
        raise
    except (ValueError, RecursionError) as exc:  # deep nesting is not a ValueError
        raise EvidenceExtensionError(
            "the Agent Card is not readable JSON"
        ) from without_document(exc)
    root = _object(document, "the Agent Card")
    capabilities = _object(root.get("capabilities", {}), "capabilities")
    extensions = capabilities.get("extensions", [])
    if not isinstance(extensions, list) or len(extensions) > MAX_EXTENSIONS:
        raise EvidenceExtensionError(f"extensions is not a list of at most {MAX_EXTENSIONS}")
    entries = [e for e in extensions if _object(e, "an extension").get("uri") == EXTENSION_URI]
    if not entries:
        return None
    if len(entries) > 1:
        raise EvidenceExtensionError("the Agent Card declares the evidence extension twice")
    if entries[0].get("required", False) is not False:
        raise EvidenceExtensionError("the evidence extension must not be marked as required")
    params = _object(entries[0].get("params"), "params")
    digest = params.get("bundle_sha256")
    if not isinstance(digest, str) or not _DIGEST.fullmatch(digest):
        raise EvidenceExtensionError("bundle_sha256 is not sha256: and 64 lowercase hex digits")
    url = _checked_url(params["bundle_url"], digest) if "bundle_url" in params else None
    return EvidenceClaim(bundle_sha256=digest, bundle_url=url)


def verify_evidence_claim(
    claim: EvidenceClaim, bundle_path: Path, *, trusted_public_pems: Sequence[bytes]
) -> BundleVerification:
    """Check the bundle at *bundle_path* against *claim*, offline.

    The bundle must be the one named, pass its own verification recipe, and be signed
    only by keys in *trusted_public_pems*. At least one key is needed: anybody can
    sign a bundle and name it in a card.

    Nothing here ties the bundle to the agent. Compare the result's
    ``manifest["subject"]`` with the run you expected.

    Raises:
        EvidenceExtensionError: on any failed check.
    """
    trusted_public_pems = tuple(trusted_public_pems)  # an empty generator is true
    if not trusted_public_pems:
        raise EvidenceExtensionError("at least one trusted public key is required")
    try:
        digest, outcome = _check_bundle(
            Path(bundle_path), trusted_public_pems=trusted_public_pems
        )
    except ScittError as exc:
        raise EvidenceExtensionError(str(exc)) from exc
    if digest != claim.bundle_sha256:
        raise EvidenceExtensionError("the Evidence Bundle is not the one the card names")
    return outcome
