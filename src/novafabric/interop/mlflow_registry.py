"""Signed attestation of an MLflow registry version against a Run Capsule (experimental).

:func:`attest_model_version` reads one numbered model version from a registry and
signs, with the caller's key, an in-toto statement whose subject is the capsule
digest. The envelope is detached: the capsule is only read, and the registry is
never written to. No weights or artifacts are downloaded.

The statement says what the signer read and when. It does not say the run used
that model; :data:`LIMITATIONS` is signed into every statement.

As in :mod:`novafabric.interop.mlflow_link`, ``MLFLOW_TRACKING_URI`` is not
consulted and ``mlflow`` is an optional import.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Protocol

from novafabric.evidence.intoto import (
    DSSE_PAYLOAD_TYPE,
    dsse_sign,
    dsse_verify,
    make_intoto_statement,
)
from novafabric.evidence.signing import verify_with_pem
from novafabric.interop.mlflow_link import (
    _ID_RE,
    MlflowLinkError,
    _capsule_identity,
    _default_client,
    _describe_source,
)
from novafabric.interop.mlflow_sync import _FINAL_STATUSES

_log = logging.getLogger(__name__)

PREDICATE_TYPE = "https://novafabric.io/mlflow-model-version/v0"
LIMITATIONS: tuple[str, ...] = (
    "Does not show that the run loaded or called this model; the signer chose the pairing.",
    "Weights were not fetched or hashed, so the model content is not identified.",
    "The registry is mutable and was read at observedAt, not when the run happened.",
    "Does not show that the registry, or whoever can write to it, is honest.",
    "A stage or alias is not recorded, and no approval or promotion is implied.",
)
_VERSION_RE = re.compile(r"[1-9][0-9]{0,17}")
_MAX_NAME = 256


class RegistryClient(Protocol):
    """The one ``mlflow.tracking.MlflowClient`` method used here."""

    def get_model_version(self, name: str, version: str) -> Any: ...


def attest_model_version(
    capsule_dir: str | Path,
    model_name: str,
    version: str,
    *,
    signer: Any,
    client: RegistryClient | None = None,
    tracking_uri: str | None = None,
) -> dict[str, Any]:
    """Return a signed DSSE envelope binding *model_name* *version* to the capsule.

    ``signer`` follows the ``dsse_sign`` protocol, e.g. ``LocalSigner``.

    Raises:
        MlflowLinkError: an alias or stage instead of a version number, unusable or
            unfinished capsule, invalid seal, no destination, or a registry that
            did not return exactly the requested version. Nothing is signed then.
    """
    if not model_name or len(model_name) > _MAX_NAME or not model_name.isprintable():
        raise MlflowLinkError("not a registered model name")
    if not _VERSION_RE.fullmatch(version):
        raise MlflowLinkError("give the numeric model version, not an alias or stage")
    run_id, digest, seal, manifest = _capsule_identity(Path(capsule_dir))
    if manifest.get("status") not in _FINAL_STATUSES:
        raise MlflowLinkError("the capsule run is not finished; attest it once it is")
    if client is None and tracking_uri is not None:
        client = _default_client(tracking_uri)  # type: ignore[assignment]
    if client is None:
        raise MlflowLinkError("attesting needs a client or a tracking_uri")
    try:
        found = client.get_model_version(model_name, version)
        returned = (str(found.name), str(found.version))
        source_run = found.run_id
        status = str(found.status)
    except Exception as exc:  # noqa: BLE001 — third-party client
        # The exception text can hold the tracking URI with its credentials.
        _log.warning("mlflow_get_model_version_failed", extra={"error_type": type(exc).__name__})
        raise MlflowLinkError("cannot read the model version from the registry") from None
    if returned != (model_name, version):
        raise MlflowLinkError("the registry returned a different model version")

    # Allowlist: source URI, description, tags and user ids can name customers or paths.
    registry: dict[str, str] = {}
    if isinstance(source_run, str) and _ID_RE.fullmatch(source_run):
        registry["sourceRunId"] = source_run
    if _ID_RE.fullmatch(status):
        registry["status"] = status
    destination = _describe_source(tracking_uri)
    if destination is not None:
        registry["destination"] = destination
    predicate = {
        "model": {"name": model_name, "version": version},
        "registry": registry,
        "capsuleRunId": run_id,
        "sealStatus": seal,
        "weightsDigestVerified": False,
        "observedAt": datetime.now(timezone.utc).isoformat(),
        "limitations": list(LIMITATIONS),
    }
    statement = make_intoto_statement(PREDICATE_TYPE, f"run-capsule/{run_id}", digest, predicate)
    return dsse_sign(statement, signer)


def verify_model_version_attestation(
    envelope: dict[str, Any], capsule_dir: str | Path, public_pem: bytes
) -> dict[str, Any]:
    """Check *envelope* offline against the capsule and a trusted key; return the predicate.

    The registry is not contacted.

    Raises:
        MlflowLinkError: bad signature, another kind of statement, an unusable
            capsule, or a capsule whose digest is not the attested one.
    """
    try:
        if envelope["payloadType"] != DSSE_PAYLOAD_TYPE:
            raise ValueError("not an in-toto envelope")
        statement = dsse_verify(
            envelope, lambda pae, sig: verify_with_pem(public_pem, pae, sig)
        )
        if statement["predicateType"] != PREDICATE_TYPE:
            raise ValueError("not a model-version statement")
        attested = statement["subject"][0]["digest"]["sha256"]
        predicate: dict[str, Any] = statement["predicate"]
    except (KeyError, IndexError, TypeError, ValueError) as exc:
        raise MlflowLinkError(f"attestation signature or content is not valid: {exc}") from exc
    _, digest, _, _ = _capsule_identity(Path(capsule_dir))
    if digest.removeprefix("sha256:") != attested:
        raise MlflowLinkError("the capsule digest is not the attested one")
    return predicate
