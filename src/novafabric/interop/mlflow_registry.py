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

"""Record which MLflow registered model version a run used (experimental).

:func:`read_registered_model` reads one model version, by version number or through an
alias, and returns a reference. :func:`record_registered_model` adds that reference to a
finished, unsealed capsule, offline. :func:`check_registered_model` asks the registry
again later and changes nothing.

An alias can be moved at any time, so it is never recorded without the version it
resolved to and the time of that answer, and an alias resolved after the run finished
is refused: it may have been moved since.

The reference is the caller's statement that the run used this version. It does not show
that the model was loaded or executed, and MLflow gives no digest of the weights. No
weights are downloaded and nothing is written to MLflow. Description, tags, stage, user
and artifact location are not recorded.

A sealed capsule cannot take a reference. :mod:`novafabric.interop.mlflow_registry_attest`
signs a separate statement about one instead.

The registry is only the one the caller names: ``MLFLOW_TRACKING_URI`` and
``MLFLOW_REGISTRY_URI`` are not consulted, and ``mlflow`` is an optional import.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal, Protocol

import yaml
from pydantic import BaseModel, ConfigDict, ValidationError

from novafabric.adapters.mlflow import _classify
from novafabric.capsule._manifest_write import (
    MANIFEST_NAME,
    ManifestWriteError,
    is_sealed,
    write_capsule_manifest,
)
from novafabric.capture.secrets import redact_secrets_in_text
from novafabric.interop.mlflow_link import (
    _ID_RE,
    MlflowLinkError,
    _capsule_identity,
    _default_client,
    _describe_source,
)
from novafabric.interop.mlflow_sync import _FINAL_STATUSES
from novafabric.provenance.model_provenance import (
    ModelProvenanceError,
    RegisteredModelRef,
    add_registered_model,
)

_log = logging.getLogger(__name__)

_VERSION_RE = re.compile(r"[1-9][0-9]{0,17}")

VersionState = Literal["same", "changed", "not_found", "unreadable"]
AliasState = Literal["not_used", "same", "moved", "unreadable"]


class RegistryClient(Protocol):
    """The two ``mlflow.tracking.MlflowClient`` methods used here."""

    def get_model_version(self, name: str, version: str) -> Any: ...

    def get_model_version_by_alias(self, name: str, alias: str) -> Any: ...


class RegisteredModelCheck(BaseModel):
    """What the registry says now about a recorded reference."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    #: ``changed``: this version number now has another source run or logged model.
    version_state: VersionState
    alias_state: AliasState
    #: The version the alias names now; only with ``same`` and ``moved``.
    alias_version: str | None = None


def _client(registry_uri: str | None, client: RegistryClient | None) -> RegistryClient:
    if client is not None:
        return client
    if registry_uri is None:
        raise MlflowLinkError("name the registry: give a registry_uri or a client")
    made: Any = _default_client(registry_uri, registry_uri=registry_uri)
    return made  # type: ignore[no-any-return]


def _identifier(value: object) -> str | None:
    """An MLflow id, or None for anything not shaped like one."""
    return value if isinstance(value, str) and _ID_RE.fullmatch(value) else None


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _failure(event: str, exc: Exception) -> str:
    status = _classify(exc)
    # Never the exception text: it can hold the registry URI with its credentials.
    _log.warning(event, extra={"status": status, "error_type": type(exc).__name__})
    return status


def _check_text(value: str, what: str) -> None:
    # "/" and ":" separate the parts of a models:/ URI, so neither is in a name.
    if not value.strip() or len(value) > 256 or not value.isprintable() or set(value) & set("/:"):
        raise MlflowLinkError(f"not a usable {what}")
    if redact_secrets_in_text(value) != value:
        raise MlflowLinkError(f"the {what} looks like a secret; not recording it")


def read_registered_model(
    name: str,
    *,
    version: str | int | None = None,
    alias: str | None = None,
    registry_uri: str | None = None,
    client: RegistryClient | None = None,
) -> RegisteredModelRef:
    """Read one model version of *name* from the registry; see the module docstring.

    Give exactly one of *version* and *alias*. To use an alias, call this before the
    run and load the model by the version in the answer.

    Raises:
        MlflowLinkError: bad arguments, no destination, ``mlflow`` not installed, or no
            usable answer from the registry. Nothing is assumed in its place.
    """
    if (version is None) == (alias is None):
        raise MlflowLinkError("give exactly one of version and alias")
    _check_text(name, "model name")
    wanted = None if version is None else str(version)
    if wanted is not None and not _VERSION_RE.fullmatch(wanted):
        raise MlflowLinkError(
            "give the numeric model version, not an alias or stage"
        )
    if alias is not None:
        _check_text(alias, "alias")
    registry = _client(registry_uri, client)
    try:
        if alias is not None:
            found = registry.get_model_version_by_alias(name, alias)
        else:
            assert wanted is not None  # noqa: S101 — exactly one was given
            found = registry.get_model_version(name, wanted)
        found_name, found_version = str(found.name), str(found.version)
        run_id, model_id = _identifier(found.run_id), _identifier(getattr(found, "model_id", None))
        status = _identifier(getattr(found, "status", None))
    except Exception as exc:  # noqa: BLE001 — third-party client; classified
        reason = _failure("mlflow_model_version_failed", exc)
        raise MlflowLinkError(f"the registry did not give the model version: {reason}") from None
    if (
        found_name != name
        or not _VERSION_RE.fullmatch(found_version)
        or (wanted is not None and found_version != wanted)
    ):
        raise MlflowLinkError("the registry answered with another model version")
    return RegisteredModelRef(
        registry="mlflow",
        name=name,
        version=found_version,
        alias=alias,
        resolved_at=_now(),
        registry_source=_describe_source(registry_uri),
        source_run_id=run_id,
        logged_model_id=model_id,
        registry_status=status,
    )


def _aware(value: object) -> datetime | None:
    """A timestamp with a time zone, or None."""
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            return None
    return value if isinstance(value, datetime) and value.tzinfo is not None else None


def record_registered_model(capsule_dir: str | Path, ref: RegisteredModelRef) -> bool:
    """Add *ref* to ``facets.model_provenance.registered_models`` of a capsule. Offline.

    Returns ``False``, and writes nothing, when the capsule already names this model
    version through the same alias (or the same lack of one). This rewrites
    ``capsule.yaml`` and so changes the capsule digest: record before you seal, link or
    publish the capsule.

    Raises:
        MlflowLinkError: unusable, unfinished or sealed capsule, an alias that was not
            resolved before the run finished, or a facet that cannot be extended.
    """
    directory = Path(capsule_dir)
    _, _, _, manifest = _capsule_identity(directory)
    if is_sealed(directory):
        raise MlflowLinkError(
            "the capsule is sealed; a reference cannot be added without breaking the seal"
        )
    if not (directory / MANIFEST_NAME).is_file():
        raise MlflowLinkError(f"the capsule has no {MANIFEST_NAME} to add a reference to")
    if manifest.get("status") not in _FINAL_STATUSES:
        raise MlflowLinkError("the capsule run is not finished; record the model once it is")
    if ref.alias is not None:
        finished, resolved = _aware(manifest.get("finished_at")), _aware(ref.resolved_at)
        if finished is None or resolved is None or resolved > finished:
            raise MlflowLinkError(
                "the alias was not shown to be resolved before the run finished, so it may name "
                "another version now; read the model again by the version the run used"
            )
    try:
        updated = add_registered_model(manifest, ref)
        if updated is None:
            return False
        write_capsule_manifest(directory, yaml.safe_dump(updated, sort_keys=False))
    except ValidationError:
        raise MlflowLinkError("facets.model_provenance of the capsule is malformed") from None
    except (ModelProvenanceError, ManifestWriteError) as exc:
        raise MlflowLinkError(f"cannot record the model: {exc}") from exc
    return True


def check_registered_model(
    ref: RegisteredModelRef,
    *,
    registry_uri: str | None = None,
    client: RegistryClient | None = None,
) -> RegisteredModelCheck:
    """Ask the registry about *ref* again. Read-only; never updates the reference.

    A failure is a state, not an exception: ``not_found`` only when the registry says
    so, otherwise ``unreadable``.

    Raises:
        MlflowLinkError: no destination, or ``mlflow`` not installed.
    """
    registry = _client(registry_uri, client)
    version_state: VersionState
    try:
        now = registry.get_model_version(ref.name, ref.version)
        if (str(now.name), str(now.version)) != (ref.name, ref.version):
            version_state = "unreadable"
        else:
            # A model deleted and made again under the same name starts at version 1.
            same = (_identifier(now.run_id), _identifier(getattr(now, "model_id", None))) == (
                ref.source_run_id,
                ref.logged_model_id,
            )
            version_state = "same" if same else "changed"
    except Exception as exc:  # noqa: BLE001 — third-party client; classified
        reason = _failure("mlflow_model_version_failed", exc)
        version_state = "not_found" if reason == "not_found" else "unreadable"
    if ref.alias is None:
        return RegisteredModelCheck(version_state=version_state, alias_state="not_used")
    try:
        target = str(registry.get_model_version_by_alias(ref.name, ref.alias).version)
        if not _VERSION_RE.fullmatch(target):
            raise ValueError("not a version number")
    except Exception as exc:  # noqa: BLE001 — third-party client; a removed alias too
        _failure("mlflow_model_alias_failed", exc)
        return RegisteredModelCheck(version_state=version_state, alias_state="unreadable")
    return RegisteredModelCheck(
        version_state=version_state,
        alias_state="same" if target == ref.version else "moved",
        alias_version=target,
    )
