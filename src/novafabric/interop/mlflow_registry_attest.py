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

"""Signed attestation of an MLflow registry version against a Run Capsule (experimental).

:func:`attest_model_version` reads one numbered model version from a registry
(:func:`~novafabric.interop.mlflow_registry.read_registered_model`) and signs, with the
caller's key, an in-toto statement whose subject is the capsule digest. The envelope is
detached: the capsule is only read, so this also works for a sealed one, and the registry
is never written to. No weights or artifacts are downloaded.

The statement says what the signer read and when. It does not say the run used
that model; :data:`LIMITATIONS` is signed into every statement.

The destination in the statement is the address that answered: no redirect is followed, and
a client has to say which registry it reads. Environment variables do not choose the
address; a workspace chosen by ``MLFLOW_WORKSPACE`` is in the statement. ``mlflow`` is an
optional import.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, get_args

from novafabric.evidence.intoto import (
    DSSE_PAYLOAD_TYPE,
    dsse_sign,
    dsse_verify,
    make_intoto_statement,
)
from novafabric.evidence.signing import verify_with_pem
from novafabric.interop.mlflow_link import (
    MlflowLinkError,
    _capsule_identity,
)
from novafabric.interop.mlflow_registry import (
    _NEVER_STATED,
    _VERSION_RE,
    CompletenessGrade,
    RegistryClient,
    grade_registered_model,
    read_registered_model,
)
from novafabric.interop.mlflow_sync import _FINAL_STATUSES

PREDICATE_TYPE = "https://novafabric.ai/mlflow-model-version/v0"
LIMITATIONS: tuple[str, ...] = (
    "Does not show that the run loaded or called this model; the signer chose the pairing.",
    "Weights were not fetched or hashed, so the model content is not identified.",
    "The registry is mutable and was read at observedAt, not when the run happened.",
    "Does not show that the registry, or whoever can write to it, is honest.",
    "A stage or alias is not recorded, and no approval or promotion is implied.",
)


def _check_completeness(predicate: Any) -> None:
    """Refuse a completeness grade that :func:`attest_model_version` would not sign.

    A statement signed before the field was added has none, and stays valid. Other keys
    of the field are ignored, so that a later addition does not break this check.
    """
    if "provenanceCompleteness" not in predicate:
        return
    graded = predicate["provenanceCompleteness"]
    if graded["grade"] not in get_args(CompletenessGrade):
        raise ValueError("unknown completeness grade")
    missing = graded["missing"]
    if not (isinstance(missing, list) and all(item in missing for item in _NEVER_STATED)):
        raise ValueError("the completeness grade does not list what MLflow never states")


def attest_model_version(
    capsule_dir: str | Path,
    model_name: str,
    version: str,
    *,
    signer: Any,
    registry_uri: str | None = None,
    client: RegistryClient | None = None,
) -> dict[str, Any]:
    """Return a signed DSSE envelope binding *model_name* *version* to the capsule.

    ``signer`` follows the ``dsse_sign`` protocol, e.g. ``LocalSigner``.

    Raises:
        MlflowLinkError: an alias or stage instead of a version number, unusable or
            unfinished capsule, invalid seal, no known destination, or a registry that
            did not return exactly the requested version in state ``READY``. Nothing is
            signed then.
    """
    run_id, digest, seal, manifest = _capsule_identity(Path(capsule_dir))
    if manifest.get("status") not in _FINAL_STATUSES:
        raise MlflowLinkError("the capsule run is not finished; attest it once it is")
    found = read_registered_model(
        model_name, version=version, registry_uri=registry_uri, client=client
    )
    if found.registry_source is None:
        raise MlflowLinkError("the client does not say which registry it reads")
    if found.registry_status != "READY":
        raise MlflowLinkError("the registry does not say that the model version is READY")
    # The source URI, description, tags and user ids can name customers or paths; none is kept.
    fields = {
        "sourceRunId": found.source_run_id,
        "loggedModelId": found.logged_model_id,
        "versionCreatedAt": found.version_created_at,
        "status": found.registry_status,
        "destination": found.registry_source,
        "workspace": found.registry_workspace,
    }
    registry = {key: value for key, value in fields.items() if value is not None}
    predicate = {
        "model": {"name": found.name, "version": found.version},
        "registry": registry,
        "capsuleRunId": run_id,
        "sealStatus": seal,
        "weightsDigestVerified": False,
        "provenanceCompleteness": grade_registered_model(found).model_dump(mode="json"),
        "observedAt": found.resolved_at,
        "limitations": list(LIMITATIONS),
    }
    statement = make_intoto_statement(PREDICATE_TYPE, f"run-capsule/{run_id}", digest, predicate)
    return dsse_sign(statement, signer)


def _check_predicate(predicate: Any) -> None:
    """Refuse what :func:`attest_model_version` would not sign, whoever signed it."""
    model, registry = predicate["model"], predicate["registry"]
    name, version = model["name"], model["version"]
    destination = registry["destination"]
    if not (isinstance(name, str) and name):
        raise ValueError("no model name")
    if not (isinstance(version, str) and _VERSION_RE.fullmatch(version)):
        raise ValueError("no numeric model version")
    if not (isinstance(destination, str) and destination):
        raise ValueError("no registry destination")
    if registry["status"] != "READY":
        raise ValueError("the model version was not READY")
    if predicate["weightsDigestVerified"] is not False:
        raise ValueError("it does not say that the weights were not verified")


def verify_model_version_attestation(
    envelope: dict[str, Any], capsule_dir: str | Path, public_pem: bytes
) -> dict[str, Any]:
    """Check *envelope* offline against the capsule and a trusted key; return the predicate.

    The registry is not contacted. A returned predicate names a numbered version that was
    ``READY`` at a named registry, and says that the weights were not verified. It does
    not say which registry you expected: compare ``predicate["registry"]`` yourself.

    Raises:
        MlflowLinkError: bad signature, another kind of statement, a statement that
            :func:`attest_model_version` would not make (including its completeness
            grade), an unusable capsule, or a
            capsule whose digest is not the attested one.
    """
    try:
        if envelope["payloadType"] != DSSE_PAYLOAD_TYPE:
            raise ValueError("not an in-toto envelope")
        statement = dsse_verify(
            envelope, lambda pae, sig: verify_with_pem(public_pem, pae, sig)
        )
        if statement["predicateType"] != PREDICATE_TYPE:
            raise ValueError("not a model-version statement")
        _check_completeness(statement["predicate"])
        (subject,) = statement["subject"]
        attested = subject["digest"]["sha256"]
        predicate: dict[str, Any] = statement["predicate"]
        _check_predicate(predicate)
    except (LookupError, TypeError, ValueError) as exc:
        raise MlflowLinkError(f"attestation signature or content is not valid: {exc}") from exc
    run_id, digest, _, _ = _capsule_identity(Path(capsule_dir))
    if digest.removeprefix("sha256:") != attested:
        raise MlflowLinkError("the capsule digest is not the attested one")
    if predicate.get("capsuleRunId") != run_id:
        raise MlflowLinkError("attestation content is not valid: it names another capsule run")
    return predicate
