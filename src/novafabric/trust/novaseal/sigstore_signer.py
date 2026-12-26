"""Sigstore keyless signing backend for NovaSeal (ADR-0071).

Uses the sigstore Python SDK 4.x to sign artifacts via OIDC-based keyless
signing.  The result is a Sigstore bundle v0.3 dict (JSON-serialisable) that
contains the signed payload, signature, Fulcio certificate, and Rekor
inclusion proof.

This module deliberately does NOT implement the ``SigningBackend`` protocol
(``sign_digest`` / ``get_cert_der``).  The Sigstore signing flow is
fundamentally different from ECDSA-digest signing: it requires an OIDC token
at sign time, produces a short-lived certificate from Fulcio, and obtains an
inclusion proof from Rekor.  The resulting artifact is a self-contained
Sigstore bundle, not a raw ECDSA signature + cert pair.

``nova seal --backend sigstore`` therefore uses a parallel signing path
(``SigstoreSigner.sign_artifact``) rather than the DSSE envelope path.
The bundle is stored alongside capsule metadata via ``SigstoreBundleStore``.

Requires: ``pip install novafabric[sigstore]``  (sigstore>=4.2.0, Apache-2.0)
"""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

log = logging.getLogger(__name__)

_BUNDLE_DIR_NAME = "sigstore"


# ---------------------------------------------------------------------------
# Verification result
# ---------------------------------------------------------------------------

#: What a capsule's Sigstore signature covers, in order of preference: a NovaSeal
#: manifest when the capsule carries one, else the capsule manifest itself.
SIGSTORE_PAYLOAD_FILES = ("manifest.json", "capsule.json", "capsule.yaml")


def sigstore_signing_payload(capsule_dir: Path) -> tuple[str, bytes] | None:
    """``(file name, bytes)`` a capsule's Sigstore signature covers, or ``None``.

    The single definition shared by ``POST /api/seal/sigstore/sign``, its verify
    route and ``nova verify --backend sigstore`` (review serve-12: the sign route
    signed caller-supplied JSON, the verify route checked a re-derived
    ``{"capsule_id": ...}``, so a real signature never verified). Read without
    following a link.
    """
    from novafabric._capsule_fs import CapsuleEntryError, read_capsule_file  # noqa: PLC0415

    for name in SIGSTORE_PAYLOAD_FILES:
        if not (capsule_dir / name).exists() and not (capsule_dir / name).is_symlink():
            continue
        try:
            return name, read_capsule_file(capsule_dir, name, operation="Sigstore signing")
        except CapsuleEntryError:
            continue  # a link or a special file is never signed
    return None


@dataclass
class SigstoreVerificationResult:
    """Result of a Sigstore bundle verification.

    Attributes:
        valid:           True if the bundle signature and Rekor proof are valid.
        identity:        The OIDC identity (email / subject) embedded in the
                         Fulcio certificate, or None if unavailable.
        rekor_log_index: Rekor v2 log index of the inclusion proof, or None.
        error:           Human-readable error message when ``valid=False``.
        trust_root_cached: True if the cached trust root was used, not a fresh one.
        public_error:    Set when ``error`` is library text: what a server answers
                         instead of it.
    """

    valid: bool
    identity: str | None
    rekor_log_index: int | None
    error: str | None
    trust_root_cached: bool = False
    public_error: str | None = None

    def __str__(self) -> str:
        parts = [f"valid={self.valid}"]
        if self.identity is not None:
            parts.append(f"identity={self.identity!r}")
        if self.rekor_log_index is not None:
            parts.append(f"rekor_log_index={self.rekor_log_index}")
        if self.error is not None:
            parts.append(f"error={self.error!r}")
        return ", ".join(parts)


#: Why nothing is sent to Sigstore on an air-gapped host.
AIR_GAPPED_REASON = (
    "NOVA_CAPTURE_LEVEL=air_gapped makes no connection to the public Sigstore services"
)


class AirGappedError(RuntimeError):
    """NOVA_CAPTURE_LEVEL=air_gapped: the connection the call needs is not made."""


def air_gapped() -> bool:
    """Whether outbound calls are refused.

    True for ``air_gapped``, spelt exactly, and for a level that is not recognised.
    """
    from novafabric.policies.capture_level import (  # noqa: PLC0415
        CaptureLevel,
        CaptureLevelPolicy,
        unrecognised_level_error,
    )

    if unrecognised_level_error() is not None:
        return True
    return CaptureLevelPolicy.from_env().level is CaptureLevel.AIR_GAPPED


def air_gapped_reason() -> str:
    """Why :func:`air_gapped` is true, for the error a user sees."""
    from novafabric.policies.capture_level import (  # noqa: PLC0415
        unrecognised_level_error,
    )

    return unrecognised_level_error() or AIR_GAPPED_REASON


class NoAmbientCredentialError(RuntimeError):
    """No ambient OIDC credential, and an interactive sign-in was not allowed."""


class TrustRootUnavailableError(RuntimeError):
    """No Sigstore trust root could be fetched or read, so nothing was judged."""


def _tuf_cache() -> tuple[str, Path, Path]:
    """The trust repository URL and its metadata and targets cache directories.

    Asked of the SDK, so the two cannot disagree. There is no public call for it.

    Raises:
        TrustRootUnavailableError: the SDK no longer provides it.
    """
    try:
        from sigstore._internal.tuf import DEFAULT_TUF_URL, _get_dirs  # noqa: PLC0415

        metadata_dir, targets_dir = _get_dirs(DEFAULT_TUF_URL)
    except Exception as exc:
        raise TrustRootUnavailableError(
            f"the sigstore package does not say where its cache is: {exc}"
        ) from exc
    return DEFAULT_TUF_URL, metadata_dir, targets_dir


def has_cached_trust_root() -> bool:
    """Whether this user holds a trust root that Sigstore once fetched.

    The cached file must be the one the fetched metadata names. Sigstore also ships
    a copy and puts it into an empty cache, before a fetch too; it may be old.

    Raises:
        TrustRootUnavailableError: the cache cannot be located.
    """
    _, metadata_dir, targets_dir = _tuf_cache()
    try:
        listed = json.loads((metadata_dir / "targets.json").read_bytes())
        named = listed["signed"]["targets"]["trusted_root.json"]["hashes"]["sha256"]
        held = hashlib.sha256((targets_dir / "trusted_root.json").read_bytes()).hexdigest()
    except (OSError, ValueError, KeyError, TypeError):
        return False
    return bool(held == named)


def fetch_trust_root() -> None:
    """Fetch the current trust root from Sigstore into the cache.

    Raises:
        TrustRootUnavailableError: it could not be fetched.
    """
    if air_gapped():
        raise TrustRootUnavailableError(f"{air_gapped_reason()}, so no trust root is fetched")
    url = _tuf_cache()[0]
    log.warning("fetching the Sigstore trust root from %s", urlsplit(url).hostname)
    try:
        from sigstore.verify import Verifier  # noqa: PLC0415

        Verifier.production()
    except Exception as exc:
        raise TrustRootUnavailableError(f"fetching the trust root: {exc}") from exc


def _load_verifier(cached_only: bool) -> tuple[Any, bool]:
    """A Sigstore verifier, and whether it uses the cached trust root.

    Without *cached_only* a fresh root is tried first, except when air-gapped.

    Raises:
        TrustRootUnavailableError: there is none to be had.
    """
    from sigstore.verify import Verifier  # noqa: PLC0415

    failure = "there is no cached trust root"
    if air_gapped():
        cached_only = True
        failure = f"{failure}, and {air_gapped_reason()}"
    if not cached_only:
        try:
            return Verifier.production(), False
        except Exception as exc:
            failure = f"fetching the trust root: {exc}"
    try:
        if has_cached_trust_root():
            return Verifier.production(offline=True), True
    except Exception as exc:
        failure = f"{failure}; the cached trust root: {exc}"
    raise TrustRootUnavailableError(failure)


# ---------------------------------------------------------------------------
# SigstoreSigner
# ---------------------------------------------------------------------------

class SigstoreSigner:
    """Sigstore keyless signing and verification (novafabric[sigstore] extra required).

    Uses the sigstore Python SDK 4.x.  At sign time, the SDK:

    1. Obtains an OIDC token from the ambient provider (GitHub Actions,
       Google Workload Identity, interactive browser flow, etc.).
    2. Exchanges the token for a short-lived Fulcio certificate.
    3. Signs the artifact digest with the ephemeral private key.
    4. Submits the certificate + signature to Rekor v2 for an inclusion proof.
    5. Returns a self-contained Sigstore bundle v0.3.

    Signing and verification always use the public Sigstore instance
    (``ClientTrustConfig.production()``). A private Rekor/Fulcio deployment is
    not supported: the SDK has no per-call override to pass, and the
    ``rekor_url`` parameter this class once took was stored and never read, so
    a private URL silently sent requests to the public instance (review
    trust-evidence-18).

    Args:
        rekor_url: Must be None. A custom Rekor URL raises ``ValueError``.
    """

    def __init__(self, rekor_url: str | None = None) -> None:
        if rekor_url is not None:
            raise ValueError(
                "a custom Rekor URL is not supported: SigstoreSigner signs and verifies "
                "against the public Sigstore instance only"
            )

    # ------------------------------------------------------------------
    # Sign
    # ------------------------------------------------------------------

    def sign_artifact(
        self, artifact_bytes: bytes, *, interactive: bool = True
    ) -> dict[str, Any]:
        """Sign *artifact_bytes* using the Sigstore keyless flow.

        Args:
            artifact_bytes: Raw bytes of the artifact to sign (e.g. the
                            JSON-serialised capsule manifest).
            interactive:    Allow the browser sign-in when there is no ambient
                            credential. A server passes ``False``: then nothing
                            is sent to Sigstore unless a credential was found.

        Returns:
            Sigstore bundle as a JSON-serialisable ``dict``.  The dict has the
            same structure as a ``sigstore.models.Bundle`` serialised to JSON.

        Raises:
            ImportError: if ``novafabric[sigstore]`` is not installed.
            NoAmbientCredentialError: ``interactive`` is ``False`` and no ambient
                          credential was found or could be obtained.
            AirGappedError: the capture level is ``air_gapped``; nothing was asked
                          of anyone.
            RuntimeError: if signing fails (no OIDC token, Rekor unavailable,
                          etc.).
        """
        # First of all: even looking for an ambient credential can be a request.
        if air_gapped():
            raise AirGappedError(f"Not signed: {air_gapped_reason()}")
        try:
            from sigstore.models import ClientTrustConfig
            from sigstore.oidc import IdentityToken, Issuer, detect_credential
            from sigstore.sign import SigningContext
        except ImportError as exc:
            raise ImportError(
                "Sigstore backend requires the sigstore package. "
                "Install it with: pip install novafabric[sigstore]"
            ) from exc

        raw_token: str | None = None
        if not interactive:
            # Before anything is asked of Sigstore: without a credential there
            # is nothing to do, and no browser to answer a sign-in.
            try:
                raw_token = detect_credential()
            except Exception as exc:
                raise NoAmbientCredentialError(
                    f"an ambient OIDC credential could not be obtained: {exc}"
                ) from exc
            if raw_token is None:
                raise NoAmbientCredentialError("no ambient OIDC credential was found")

        try:
            trust_config = ClientTrustConfig.production()

            # Ambient credential (CI: GitHub Actions, GCP, …) first; fall back
            # to the interactive OAuth browser flow.
            if interactive:
                raw_token = detect_credential()
            if raw_token is not None:
                identity = IdentityToken(raw_token)
            else:
                issuer = Issuer(trust_config.signing_config.get_oidc_url())
                identity = issuer.identity_token()

            signing_ctx = SigningContext.from_trust_config(trust_config)
            with signing_ctx.signer(identity) as signer:
                bundle = signer.sign_artifact(artifact_bytes)

            bundle_dict: dict[str, Any] = json.loads(bundle.to_json())
            return bundle_dict

        except Exception as exc:
            raise RuntimeError(f"Sigstore signing failed: {exc}") from exc

    # ------------------------------------------------------------------
    # Verify
    # ------------------------------------------------------------------

    def verify_bundle(
        self,
        bundle_dict: dict[str, Any],
        artifact_bytes: bytes,
        *,
        cached_only: bool = False,
    ) -> SigstoreVerificationResult:
        """Verify a Sigstore bundle against *artifact_bytes*.

        Args:
            bundle_dict:    Sigstore bundle as returned by ``sign_artifact``.
            artifact_bytes: The original artifact bytes (used to recompute the
                            digest for verification).
            cached_only:    Use the cached trust root and fetch nothing. By
                            default the root is fetched, and the cached one is
                            used if that fails.

        Raises:
            TrustRootUnavailableError: there is no trust root to judge with; the
                            signature was neither accepted nor rejected.

        Returns:
            ``SigstoreVerificationResult`` with ``valid``, ``identity``,
            ``rekor_log_index``, and ``error`` fields.
        """
        try:
            from sigstore.models import Bundle
            from sigstore.verify import Verifier  # noqa: F401
        except ImportError:
            return SigstoreVerificationResult(
                valid=False,
                identity=None,
                rekor_log_index=None,
                error=(
                    "Sigstore backend requires the sigstore package. "
                    "Install it with: pip install novafabric[sigstore]"
                ),
            )

        # Outside the block below: without a trust root nothing is judged, which
        # must not read as an invalid signature.
        verifier, cached = _load_verifier(cached_only)

        try:
            bundle_json = json.dumps(bundle_dict)
            bundle = Bundle.from_json(bundle_json)

            from sigstore.verify.policy import UnsafeNoOp

            # UnsafeNoOp mirrors the previous no-identity-policy behaviour:
            # signature/SCT/Rekor inclusion are verified; the signing identity
            # is extracted below and surfaced to the caller for human review.
            verifier.verify_artifact(artifact_bytes, bundle, UnsafeNoOp())

            # Extract identity from Fulcio cert SAN
            identity = _extract_identity(bundle_dict)
            rekor_log_index = _extract_rekor_log_index(bundle_dict)

            return SigstoreVerificationResult(
                valid=True,
                identity=identity,
                rekor_log_index=rekor_log_index,
                error=None,
                trust_root_cached=cached,
            )

        except Exception as exc:
            return SigstoreVerificationResult(
                valid=False,
                identity=None,
                rekor_log_index=None,
                error=str(exc),
                trust_root_cached=cached,
                public_error=(
                    "the Sigstore signature, its certificate or its transparency log "
                    "proof did not verify"
                ),
            )


# ---------------------------------------------------------------------------
# SigstoreBundleStore
# ---------------------------------------------------------------------------

class SigstoreBundleStore:
    """Persist and retrieve Sigstore bundles alongside capsule metadata.

    Bundles are stored as JSON files at::

        <home>/<_BUNDLE_DIR_NAME>/<capsule_id>.bundle.json

    where ``<home>`` defaults to ``~/.novafabric/`` but can be overridden by
    passing an explicit ``home`` path to each method.

    The store is deliberately stateless (no database connection, no global
    state).  Each method takes a ``home`` parameter so that tests can redirect
    to a temporary directory without monkeypatching.
    """

    @staticmethod
    def store_bundle(capsule_id: str, bundle_dict: dict[str, Any], home: Path) -> Path:
        """Write *bundle_dict* to disk for *capsule_id*.

        Args:
            capsule_id:  Capsule identifier (SHA-256 hex or ULID).
            bundle_dict: Sigstore bundle as returned by ``SigstoreSigner.sign_artifact``.
            home:        Root directory (e.g. ``~/.novafabric``).

        Returns:
            ``Path`` to the written bundle file.
        """
        from novafabric._safe_path import atomic_write_bytes  # noqa: PLC0415
        from novafabric.capsule._manifest_write import check_export_directory  # noqa: PLC0415

        check_export_directory(home)
        bundle_dir = home / _BUNDLE_DIR_NAME
        bundle_dir.mkdir(parents=True, exist_ok=True)
        bundle_path = bundle_dir / f"{capsule_id}.bundle.json"
        data = json.dumps(bundle_dict, indent=2).encode("utf-8")
        atomic_write_bytes(bundle_path, data, mode=None)
        log.debug("Sigstore bundle stored: %s", bundle_path)
        return bundle_path

    @staticmethod
    def load_bundle(capsule_id: str, home: Path) -> dict[str, Any] | None:
        """Load the Sigstore bundle for *capsule_id*, or ``None`` if absent.

        Args:
            capsule_id: Capsule identifier.
            home:       Root directory (same value as used in ``store_bundle``).

        Returns:
            Bundle dict, or ``None`` if no bundle exists for *capsule_id*.
        """
        bundle_path = home / _BUNDLE_DIR_NAME / f"{capsule_id}.bundle.json"
        if not bundle_path.exists():
            return None
        try:
            data: dict[str, Any] = json.loads(bundle_path.read_text(encoding="utf-8"))
            return data
        except (json.JSONDecodeError, OSError) as exc:
            log.warning("Failed to read Sigstore bundle %s: %s", bundle_path, exc)
            return None


# ---------------------------------------------------------------------------
# Helpers (internal)
# ---------------------------------------------------------------------------

def _extract_identity(bundle_dict: dict[str, Any]) -> str | None:
    """Extract the OIDC subject identity from a Sigstore bundle dict."""
    try:
        # Sigstore bundle v0.3: verificationMaterial.certificate.rawBytes (base64)
        # The identity is in the cert's SAN (Subject Alternative Name).
        # We look in the verification material for the certificate chain first,
        # then fall back to the leaf certificate field.
        cert_chain = (
            bundle_dict.get("verificationMaterial", {})
            .get("x509CertificateChain", {})
            .get("certificates", [])
        )
        if cert_chain:
            # First cert in the chain is the leaf (Fulcio) certificate.
            raw_b64 = cert_chain[0].get("rawBytes", "")
        else:
            raw_b64 = (
                bundle_dict.get("verificationMaterial", {})
                .get("certificate", {})
                .get("rawBytes", "")
            )

        if not raw_b64:
            return None

        import base64

        from cryptography import x509 as crypt_x509

        der = base64.b64decode(raw_b64)
        cert = crypt_x509.load_der_x509_certificate(der)

        # Sigstore uses SAN with a URI or email for the identity.
        try:
            san = cert.extensions.get_extension_for_class(crypt_x509.SubjectAlternativeName)
            uris = san.value.get_values_for_type(crypt_x509.UniformResourceIdentifier)
            if uris:
                return uris[0]
            emails = san.value.get_values_for_type(crypt_x509.RFC822Name)
            if emails:
                return emails[0]
        except Exception:
            # No readable SAN: the subject is tried next. A Sigstore (Fulcio) leaf's
            # subject is empty, so for one of those no signer is named.
            pass

        return cert.subject.rfc4514_string() or None

    except Exception:
        # The identity is informational; a bundle it cannot be read from has none.
        return None


def _extract_rekor_log_index(bundle_dict: dict[str, Any]) -> int | None:
    """Extract the Rekor v2 log index from a Sigstore bundle dict."""
    try:
        tlog_entries = (
            bundle_dict.get("verificationMaterial", {})
            .get("tlogEntries", [])
        )
        if tlog_entries:
            log_index = tlog_entries[0].get("logIndex")
            if log_index is not None:
                return int(log_index)
    except Exception:
        # The log index is informational; a bundle it cannot be read from has none.
        pass
    return None
