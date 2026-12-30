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
"""The read operations a console may run on this server (experimental).

Each entry of :data:`OPERATIONS` is one ``nova`` command that only reads. Its route,
``POST /api/console/read/<slug>``, is generated from the entry by
:mod:`novafabric.serve.routers.console_read` and mounted with ``nova serve --console-read``
only. What every operation keeps to:

* it changes nothing: a store, or a table of the registry, that does not exist reads as
  empty and is not created;
* its parameters are a closed model with no path option, and the server passes its own
  store locations (:class:`ReadStores`);
* it names its scope and the stores it reads (:data:`~novafabric.serve.tenancy.STORE_TENANCY`);
* its answer is bounded in rows and bytes, and says so in ``truncated``.
"""

from __future__ import annotations

import itertools
import json
import os
import re
import sqlite3
import stat
import time
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timezone
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, Final, Literal, TypeVar
from urllib.parse import urlsplit

from fastapi import HTTPException
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from novafabric._oneline import shown_verdict
from novafabric._safe_path import is_safe_path_segment
from novafabric._sqlite_util import database_is_absent
from novafabric.registry.read_only import RowLimit, read_registry
from novafabric.serve.authz import Scope
from novafabric.serve.reader_text import Position, clean_record, clean_text, shows_all
from novafabric.serve.reports import MAX_LISTED_ROWS
from novafabric.serve.tenancy import STORE_TENANCY
from novafabric.serve.view_ids import shown_view_id, stored_view_ref
from novafabric.support_bundle._redact import REDACTED

__all__ = [
    "MAX_RESPONSE_BYTES",
    "KeyStoreBusyError",
    "OPERATIONS",
    "Answer",
    "ReadNotFoundError",
    "ReadOperation",
    "ReadStores",
    "ReadTooLargeError",
    "ReadUnusableError",
    "ReadUnavailableError",
    "RedactionLimitError",
    "StreamsLimitError",
    "job_for_reader",
    "operation_index",
    "without_run_text",
]

#: The largest answer sent, in bytes.
MAX_RESPONSE_BYTES: Final = 4 * 1024 * 1024
#: Kept free of it for what is around the rows.
_ENVELOPE_BYTES: Final = 64 * 1024
#: The largest stored prompt version that is read, also to compare it.
_MAX_PROMPT_BYTES: Final = MAX_RESPONSE_BYTES
#: The largest stored eval card or score config that is read.
_MAX_STORED_RECORD_BYTES: Final = MAX_RESPONSE_BYTES
#: The largest lineage graph that is reported on. Its time grows with the work: the
#: nodes that betweenness starts from, times the nodes and edges it walks from each.
#: These keep a report within the time of one request.
_MAX_GRAPH_NODES: Final = 2_000
_MAX_GRAPH_EDGES: Final = 8_000
_MAX_GRAPH_WORK: Final = 8_000_000
#: The largest log or record file that is read: a score or comment log, an experiment.
_MAX_LOG_BYTES: Final = 16 * 1024 * 1024
#: The score logs that one experiment comparison reads, together.
_MAX_COMPARED_BYTES: Final = 64 * 1024 * 1024
#: The largest run whose every file is read: to hash it, or to verify its seal.
_MAX_HASHED_BYTES: Final = 256 * 1024 * 1024

if TYPE_CHECKING:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    from novafabric.capsule.comments import Comment
    from novafabric.cli.hitl import Manifest
    from novafabric.eval.card import EvalCard
    from novafabric.eval.scores import Score
    from novafabric.federation.trust_path import PinnedAnchor
    from novafabric.jobs.models import Job
    from novafabric.kg.isolated import IsolatedKG
    from novafabric.retention.holds import HoldLocations

_T = TypeVar("_T")


class ReadNotFoundError(Exception):
    """What the parameters name does not exist. The message is safe for a caller."""


class ReadTooLargeError(Exception):
    """What was asked for is over the size that is read or sent.

    A message, when there is one, is safe for a caller.
    """


class ReadUnusableError(Exception):
    """What was found cannot give an answer. The message is safe for a caller."""


class ReadUnavailableError(Exception):
    """A part of this server cannot answer now. The message is safe for a caller."""


class _StoredErrorKind(Exception):
    """What the server log keeps of an error whose message can quote a stored record."""


class ReadLimitError(ReadTooLargeError):
    """A run's ``capsule.yaml`` is over the read limit of this request."""


class StreamsLimitError(ReadTooLargeError):
    """A run's evidence streams and chains are over what is read of them."""


class RedactionLimitError(ReadTooLargeError):
    """A run's ``redaction_manifest.json`` is over what is read of it."""


class KeyStoreBusyError(Exception):
    """The key store can only be read from a copy now, and no copy of it is made."""


@dataclass(frozen=True)
class ReadStores:
    """Where this server's stores are. A request cannot choose one."""

    registry: Path
    sessions: Path
    views: Path
    #: The directory whose ``.novafabric/`` holds the project's price catalog.
    project: Path
    user_config: Path
    experiments: Path
    jobs: Path
    #: ``$NOVAFABRIC_HOME``, which holds the scores of sealed capsules.
    data_home: Path
    #: The server's capsule directory. A run is found in it by id only.
    capsules: Path | None = None
    #: The per-subject key store of this home (``dek.db``).
    keys: Path | None = None
    #: The ``time.monotonic()`` until which the answer is waited for.
    deadline: float | None = None
    #: The ``nova server`` configuration that the server card describes.
    server_config: Path | None = None
    #: The server's knowledge-graph store, and the gateway that opens it in a worker.
    kg: Path | None = None
    kg_worker: Callable[[], IsolatedKG] | None = None
    #: The server's legal-hold locations, which also remember storage that went away.
    holds: HoldLocations | None = None

    @classmethod
    def of_this_server(
        cls,
        db_path: Path | None = None,
        *,
        capsules: Path | None = None,
        kg: Path | None = None,
        kg_worker: Callable[[], IsolatedKG] | None = None,
        holds: HoldLocations | None = None,
    ) -> ReadStores:
        """The locations the ``nova`` commands use when they are started here, now."""
        from novafabric._paths import nova_home  # noqa: PLC0415
        from novafabric.cost.pricing_catalog import user_catalog_dir  # noqa: PLC0415
        from novafabric.eval.experiment import default_experiments_dir  # noqa: PLC0415
        from novafabric.jobs.store import default_jobs_db_path  # noqa: PLC0415
        from novafabric.registry.store import get_db_path  # noqa: PLC0415
        from novafabric.session.manifest import sessions_root  # noqa: PLC0415
        from novafabric.views import default_views_dir  # noqa: PLC0415

        try:
            from novafabric.server.config import default_config_path  # noqa: PLC0415
        except ImportError:  # without the [server] extra the card reads no file either
            server_config = None
        else:
            server_config = default_config_path().absolute()

        return cls(
            registry=(db_path or get_db_path()).absolute(),
            sessions=sessions_root().absolute(),
            views=default_views_dir().absolute(),
            project=Path.cwd(),
            user_config=user_catalog_dir().absolute(),
            experiments=default_experiments_dir().absolute(),
            jobs=default_jobs_db_path().absolute(),
            data_home=nova_home().absolute(),
            capsules=capsules.absolute() if capsules is not None else None,
            keys=nova_home().absolute() / "dek.db",
            server_config=server_config,
            kg=kg.absolute() if kg is not None else None,
            kg_worker=kg_worker,
            holds=holds,
        )


@dataclass(frozen=True)
class Answer:
    """What an operation found: the record or the list its command prints with ``--json``."""

    result: Any
    truncated: bool = False
    #: Fixed sentences, without a path or anything that is stored.
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True, kw_only=True)
class ReadOperation:
    """One read: what it is called, who may run it, and how much it may answer."""

    id: str
    slug: str
    #: The command that prints the same result.
    command: str
    params: type[BaseModel]
    #: The :data:`~novafabric.serve.tenancy.STORE_TENANCY` names of what it reads.
    stores: tuple[str, ...]
    run: Callable[[ReadStores, Any, int], Answer] = field(repr=False)
    #: Required: there is no default that would admit a caller by accident.
    scope: Scope | None = None
    #: The fields of its answer, at any depth, that can hold a path of the server. Only
    #: ``admin`` gets such a path whole. Other text is changed only by ``for_reader``.
    path_fields: frozenset[str] = frozenset()
    #: Those that hold a location relative to a store, then ``@`` and a digest. Below
    #: ``admin`` only its last component is shown.
    name_fields: frozenset[str] = frozenset()
    #: The result as a role below ``admin`` gets it, before the paths are shortened.
    for_reader: Callable[[ReadStores, Any], Any] | None = None
    #: The result of every caller with its long texts cut, and whether one was. Applied
    #: after ``for_reader``.
    shorten: Callable[[Any], tuple[Any, bool]] | None = None
    #: Of each list in the answer.
    max_rows: int = MAX_LISTED_ROWS
    timeout_seconds: float = 10.0
    #: One call at a time: for a read whose work takes seconds of one processor.
    alone: bool = False

    @property
    def path(self) -> str:
        return f"/api/console/read/{self.slug}"

    @property
    def capability(self) -> str:
        """Its name in the capability list of ``GET /api/version``."""
        return f"console_read_{self.slug.replace('-', '_')}"


_SLUG: Final = re.compile(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*")


def operation_index(operations: Iterable[ReadOperation]) -> dict[str, ReadOperation]:
    """*operations* by id.

    Raises:
        ValueError: one has no scope a credential can hold, takes parameters it does not
            declare, has no limit, reads an undeclared store, or repeats an id or a slug.
    """
    index: dict[str, ReadOperation] = {}
    slugs: set[str] = set()
    for op in operations:
        if not isinstance(op.scope, Scope) or op.scope is Scope.public:
            raise ValueError(f"read operation {op.id!r} declares no scope")
        if op.params.model_config.get("extra") != "forbid":
            raise ValueError(f"the parameters of read operation {op.id!r} are not closed")
        if op.max_rows < 1 or op.timeout_seconds <= 0:
            raise ValueError(f"read operation {op.id!r} has no row or time limit")
        if not op.stores or not set(op.stores) <= set(STORE_TENANCY):
            raise ValueError(f"read operation {op.id!r} reads a store STORE_TENANCY lacks")
        if not _SLUG.fullmatch(op.slug):
            raise ValueError(f"read operation {op.id!r} has the slug {op.slug!r}")
        if op.id in index or op.slug in slugs:
            raise ValueError(f"read operation {op.id!r} is registered twice")
        index[op.id] = op
        slugs.add(op.slug)
    return index


# ---------------------------------------------------------------------------
# Parameters
# ---------------------------------------------------------------------------

_MAX_TEXT: Final = 512


def _not_a_path(value: str) -> str:
    """Refuse text that could be read as a location.

    No operation opens a file its parameters name. This keeps such a value from reaching
    one if that ever changes. ``meta-llama/Llama-3.1`` is a model id and stays valid.
    """
    if not value.isprintable():
        raise ValueError("control characters are not allowed")
    for part in re.split(r"[:@]", value):
        if part.startswith(("/", "\\", "~")) or {".", ".."} & set(re.split(r"[/\\]", part)):
            raise ValueError("a path is not accepted here")
    return value


def _label_name(value: str) -> str:
    from novafabric.spec.asset_labels import validate_label_name  # noqa: PLC0415

    return validate_label_name(value)


def _asset(value: str) -> str:
    from novafabric.registry.labels import split_asset  # noqa: PLC0415

    split_asset(value)
    return value


def _prompt_ref(value: str) -> str:
    from novafabric.registry.prompts import split_prompt_ref  # noqa: PLC0415

    split_prompt_ref(value)
    return value


def _prompt_version_ref(value: str) -> str:
    from novafabric.registry.prompts import split_prompt_ref  # noqa: PLC0415

    split_prompt_ref(value, require_version=True)
    return value


def _segment(value: str) -> str:
    if not is_safe_path_segment(value):
        raise ValueError("one name is accepted here, not a path")
    return value


_DIGEST: Final = re.compile(r"sha256:[0-9a-f]{64}")
_ASSET_SUBJECT: Final = re.compile(r"asset://[^/]+/[^@]+@.+")


def _comment_subject(value: str) -> str:
    """A run id, the ``sha256:`` digest of a subject, or an ``asset://`` reference."""
    if value.startswith("asset://"):
        steps = set(re.split(r"[/@\\]", value.removeprefix("asset://")))
        if not value.isprintable() or not _ASSET_SUBJECT.fullmatch(value) or {".", ".."} & steps:
            raise ValueError("not an asset://<type>/<name>@<version> reference")
    elif value.startswith("sha256:"):
        if not _DIGEST.fullmatch(value):
            raise ValueError("not a sha256:<hex> digest")
    else:
        _segment(_not_a_path(value))
    return value


def _day(value: str) -> str:
    date.fromisoformat(value)
    return value


_Text = Annotated[str, Field(min_length=1, max_length=_MAX_TEXT), AfterValidator(_not_a_path)]
_Asset = Annotated[_Text, AfterValidator(_asset)]
_Label = Annotated[_Text, AfterValidator(_label_name)]
_Segment = Annotated[_Text, Field(max_length=128), AfterValidator(_segment)]
_ExperimentId = Annotated[str, Field(pattern=r"^[0-7][0-9A-HJKMNP-TV-Z]{25}$")]
_Probability = Annotated[float, Field(gt=0, lt=1)]


class _Params(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class NoParams(_Params):
    """An empty object."""


class AssetParams(_Params):
    asset: _Asset = Field(description="[<asset_type>:]<asset_name>")


class AssetLabelParams(AssetParams):
    label: _Label


class AssetOptionalLabelParams(AssetParams):
    label: _Label | None = None


class PromptRefParams(_Params):
    ref: Annotated[_Text, AfterValidator(_prompt_ref)] = Field(
        description="<prompt_id> (latest) or <prompt_id>@<version>"
    )


class PromptIdParams(_Params):
    prompt_id: _Text


class PromptDiffParams(_Params):
    ref_a: Annotated[_Text, AfterValidator(_prompt_version_ref)] = Field(
        description="<prompt_id>@<version>"
    )
    ref_b: Annotated[_Text, AfterValidator(_prompt_version_ref)] = Field(
        description="<prompt_id>@<version>"
    )


class ScoreConfigParams(_Params):
    all_versions: bool = False


def _card_ref(value: str) -> str:
    card_id, _, version = value.rpartition("@")
    if not card_id or not version:
        raise ValueError("expected <card_id>@<version>")
    return value


class CardRefParams(_Params):
    ref: Annotated[_Text, AfterValidator(_card_ref)] = Field(description="<card_id>@<version>")


#: One PEM block, of a public key: a private key is never taken.
_PEM_PUBLIC_KEY: Final = re.compile(
    r"\s*-----BEGIN PUBLIC KEY-----\s[A-Za-z0-9+/=\s]+-----END PUBLIC KEY-----\s*"
)


def _public_key_pem(value: str) -> str:
    if not _PEM_PUBLIC_KEY.fullmatch(value) or _ed25519_key(value) is None:
        raise ValueError("one PEM Ed25519 public key is accepted here")
    return value


def _ed25519_key(pem: str) -> Ed25519PublicKey | None:
    from cryptography.exceptions import UnsupportedAlgorithm  # noqa: PLC0415
    from cryptography.hazmat.primitives.asymmetric.ed25519 import (  # noqa: PLC0415
        Ed25519PublicKey,
    )
    from cryptography.hazmat.primitives.serialization import load_pem_public_key  # noqa: PLC0415

    try:
        key = load_pem_public_key(pem.strip().encode("ascii"))
    except (ValueError, UnsupportedAlgorithm):
        return None
    return key if isinstance(key, Ed25519PublicKey) else None


class CardVerifyParams(CardRefParams):
    trusted_key: (
        Annotated[str, Field(min_length=1, max_length=4096), AfterValidator(_public_key_pem)]
        | None
    ) = Field(
        default=None,
        description="One PEM Ed25519 public key; without it no signature is checked",
    )


class ScoreConfigRefParams(_Params):
    ref: _Text = Field(description="<name> (latest), <name>@<version> or sha256:<hex>")


class ScoreConfigNameParams(_Params):
    name: _Text


class PromptListParams(_Params):
    prompt_id: _Text | None = None
    status: Annotated[_Text, Field(max_length=64)] | None = None


class InsightsParams(_Params):
    top: Annotated[int, Field(ge=0, le=500)] = 10


class PricingParams(_Params):
    model_id: _Text
    at: (
        Annotated[str, Field(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$"), AfterValidator(_day)]
        | None
    ) = Field(
        default=None, description="The day whose price is wanted, YYYY-MM-DD (default: today)"
    )


_RunId = Annotated[_Text, Field(max_length=128)]


class RunParams(_Params):
    run_id: _RunId = Field(description="The id of a run in this server's capsule directory")


#: The command's caps on ``--anchor`` and ``--revoked`` (``novafabric.cli.trust_path``).
_MAX_PINS: Final = 32
_MAX_REVOKED: Final = 256
#: ``MAX_ORG_ID_LENGTH`` of ``novafabric.federation.trust_path``.
_OrgId = Annotated[str, Field(min_length=1, max_length=256)]


def _pinned_anchor(org: str, public_key: str) -> PinnedAnchor:
    """The anchor that *org* and the PEM *public_key* name.

    Raises:
        ValueError: not one PEM public key block, a key of another kind, or no org id.
            It repeats neither value.
    """
    from novafabric.federation.facet import FederationError  # noqa: PLC0415
    from novafabric.federation.trust_path import PinnedAnchor  # noqa: PLC0415

    refusal = "an anchor is an org id and one Ed25519 or ECDSA P-256 PEM public key"
    # The text is looked at before it is parsed: nothing but one public key is loaded.
    if not _PEM_PUBLIC_KEY.fullmatch(public_key):
        raise ValueError(refusal)
    try:
        return PinnedAnchor.from_pem(org, public_key.strip().encode("ascii"))
    except FederationError:
        raise ValueError(refusal) from None


class AnchorPin(_Params):
    """A trust anchor the caller pins: the command's ``--anchor``, with the key as text."""

    org: _OrgId
    public_key: Annotated[str, Field(min_length=1, max_length=4096)] = Field(
        description="One Ed25519 or ECDSA P-256 public key, PEM text"
    )

    @model_validator(mode="after")
    def _is_an_anchor(self) -> AnchorPin:
        _pinned_anchor(self.org, self.public_key)
        return self


class TrustPathVerifyParams(RunParams):
    anchors: Annotated[list[AnchorPin], Field(min_length=1, max_length=_MAX_PINS)] = Field(
        description="The anchors you pin; the capsule's own are never used"
    )
    max_depth: Annotated[int, Field(ge=0)] | None = Field(
        default=None, description="Most hops you accept; more is flagged"
    )
    revoked: Annotated[list[_OrgId], Field(max_length=_MAX_REVOKED)] = Field(
        default_factory=list, description="Revoked org ids or sha256 key digests"
    )
    strict_depth: bool = Field(
        default=False, description="Fail a path that overruns a signed max_path_length"
    )


class TeleopParams(RunParams):
    direction: Literal["autonomy_to_human", "human_to_autonomy"] | None = Field(
        default=None, description="Only the handoffs in this direction"
    )


class ControlParams(RunParams):
    action: Annotated[_Text, Field(max_length=128)] | None = Field(
        default=None, description="Only the decisions whose governed_action_ref is this digest"
    )


class TripwireParams(RunParams):
    framework: (
        Literal["anthropic_rsp", "openai_preparedness", "deepmind_fsf", "other"] | None
    ) = Field(default=None, description="Only the triggers of this framework")


class SignalParams(RunParams):
    type: Literal["deception", "sandbagging", "autonomy", "elicitation"] | None = Field(
        default=None, description="Only this kind of signal"
    )


class QueueParams(_Params):
    queue_ref: _Segment = Field(description="The id or name of an annotation queue")


class CommentListParams(_Params):
    subject: Annotated[
        str, Field(min_length=1, max_length=_MAX_TEXT), AfterValidator(_comment_subject)
    ] = Field(description="A run id, an asset:// reference, or a sha256: digest with run_id")
    run_id: _Segment | None = Field(
        default=None, description="The run that holds the comments on a sha256: digest"
    )
    all_records: bool = False

    @model_validator(mode="after")
    def _one_run(self) -> CommentListParams:
        if self.subject.startswith("sha256:") is (self.run_id is None):
            raise ValueError("run_id goes with a sha256: digest, and only with one")
        return self


class ScoreListParams(RunParams):
    source: Literal["human", "heuristic", "code", "judge"] | None = Field(
        default=None, description="Only the scores from this source"
    )


class ExperimentParams(_Params):
    experiment_id: _ExperimentId


class CompareParams(_Params):
    baseline: _ExperimentId
    candidate: _ExperimentId
    metric: _Text = "exact_match"
    p0: _Probability = 0.9
    p1: _Probability = 0.7
    alpha: _Probability = 0.05
    beta: _Probability = 0.05

    @model_validator(mode="after")
    def _ordered(self) -> CompareParams:
        if not self.p1 < self.p0:
            raise ValueError("p1 must be below p0")
        return self


class JobListParams(_Params):
    state: Literal["queued", "running", "succeeded", "failed", "cancelled"] | None = None
    kind: _Text | None = None
    tenant: _Text | None = None
    limit: Annotated[int, Field(ge=1, le=1000)] = 100


class JobParams(_Params):
    job_id: _Segment


def _printable(value: str) -> str:
    if not value.isprintable():
        raise ValueError("control characters are not allowed")
    return value


class MemoryTraceParams(RunParams):
    # Compared with the recorded keys and nothing else, so "/memories/a.md" is one.
    key: Annotated[str, Field(min_length=1, max_length=_MAX_TEXT), AfterValidator(_printable)]
    also: list[_RunId] = Field(
        default_factory=list, max_length=32, description="Further runs to search"
    )


def _registry_name(value: str) -> str:
    from novafabric.retention.holds import validate_registry_name  # noqa: PLC0415

    return validate_registry_name(value)


_Registry = Annotated[_Text, Field(max_length=255), AfterValidator(_registry_name)]


class RetentionParams(_Params):
    registry: _Registry = Field(description="Registry name")


class RetentionPlanParams(RetentionParams):
    action: Literal["expire-metadata", "purge", "crypto-shred"] | None = Field(
        default=None, description="Only consider bindings with this action"
    )


class RetentionExplainParams(RetentionParams):
    capsule_id: _Segment = Field(description="The id of a run in this server's capsule directory")


# ---------------------------------------------------------------------------
# Helpers of the operations
# ---------------------------------------------------------------------------


@contextmanager
def _prompt_errors() -> Iterator[None]:
    from novafabric.registry.prompts import (  # noqa: PLC0415
        PromptIntegrityError,
        PromptNotFoundError,
        PromptTooLargeError,
    )

    try:
        yield
    except PromptIntegrityError:
        raise  # a kind of PromptNotFoundError, but the version is there
    except PromptNotFoundError as exc:
        raise ReadNotFoundError(_NO_PROMPT) from exc
    except PromptTooLargeError as exc:
        raise ReadTooLargeError from exc


def _row_bytes(row: Any) -> int:
    return len(json.dumps(row))


def _cut(
    rows: Iterable[_T], most: int, weigh: Callable[[_T], int] = _row_bytes
) -> tuple[list[_T], bool]:
    """The first rows, at most *most* and what one answer can hold, and whether more exist.

    *weigh* is for rows that the answer does not hold as they are.
    """
    kept: list[_T] = []
    room = MAX_RESPONSE_BYTES - _ENVELOPE_BYTES
    for row in rows:
        room -= weigh(row) + 2
        if len(kept) == most or room < 0:
            return kept, True
        kept.append(row)
    return kept, False


def _registry_list(
    stores: ReadStores,
    most: int,
    rows: Callable[[sqlite3.Connection, RowLimit], Iterable[Any]],
) -> Answer:
    """*rows* of the registry, which reads no more than one answer can hold."""

    def query(conn: sqlite3.Connection) -> Answer:
        limit = _row_limit(most)
        kept, cut = _cut(rows(conn, limit), most)
        return Answer(kept, cut or limit.cut)

    return _registry_read(stores, query)


def _row_limit(most: int) -> RowLimit:
    return RowLimit(most, MAX_RESPONSE_BYTES - _ENVELOPE_BYTES)


def _registry_read(stores: ReadStores, query: Callable[[sqlite3.Connection], _T]) -> _T:
    """*query* on the registry with every table that the operations name."""
    from novafabric.eval.annotation_store import _ensure_tables  # noqa: PLC0415
    from novafabric.eval.registry import _ensure_table as ensure_card_table  # noqa: PLC0415
    from novafabric.eval.score_config_catalog import _ensure_table  # noqa: PLC0415
    from novafabric.lineage._store import LineageStore  # noqa: PLC0415
    from novafabric.registry.labels import ensure_label_schema  # noqa: PLC0415
    from novafabric.registry.protected_labels import ensure_protected_schema  # noqa: PLC0415
    from novafabric.registry.store import init_schema  # noqa: PLC0415

    schemas = (
        init_schema,
        ensure_label_schema,
        ensure_protected_schema,
        _ensure_tables,
        _ensure_table,
        ensure_card_table,
        LineageStore.ensure_schema,
    )
    return read_registry(stores.registry, schemas, query, deadline=stores.deadline)


def _unreadable(count: int, what: str) -> tuple[str, ...]:
    return (f"{count} {what} cannot be read and is not listed",) if count else ()


# ---------------------------------------------------------------------------
# The operations
# ---------------------------------------------------------------------------


def _label_get(stores: ReadStores, params: AssetLabelParams, most: int) -> Answer:
    from novafabric.registry.labels import (  # noqa: PLC0415
        LabelNotFoundError,
        get_label,
        split_asset,
    )

    asset_type, name = split_asset(params.asset)
    try:
        return Answer(
            _registry_read(
                stores, lambda c: get_label(name, params.label, asset_type=asset_type, conn=c)
            )
        )
    except LabelNotFoundError as exc:
        raise ReadNotFoundError("the label does not resolve on this asset") from exc


def _label_list(stores: ReadStores, params: AssetParams, most: int) -> Answer:
    from novafabric.registry.labels import list_labels, split_asset  # noqa: PLC0415

    asset_type, name = split_asset(params.asset)
    return _registry_list(
        stores, most, lambda c, limit: list_labels(name, asset_type=asset_type, conn=c, limit=limit)
    )


def _label_history(stores: ReadStores, params: AssetOptionalLabelParams, most: int) -> Answer:
    from novafabric.registry.labels import label_history, split_asset  # noqa: PLC0415

    name = split_asset(params.asset)[1]  # as the command: the log is kept by name
    return _registry_list(
        stores, most, lambda c, limit: label_history(name, params.label, conn=c, limit=limit)
    )


def _label_status(stores: ReadStores, params: AssetOptionalLabelParams, most: int) -> Answer:
    from novafabric.registry.labels import split_asset  # noqa: PLC0415
    from novafabric.registry.protected_labels import label_status  # noqa: PLC0415

    name = split_asset(params.asset)[1]

    def query(conn: sqlite3.Connection) -> tuple[dict[str, Any], bool]:
        limit = _row_limit(most)
        return label_status(name, params.label, conn=conn, limit=limit), limit.cut

    status, truncated = _registry_read(stores, query)
    for key, value in status.items():
        if isinstance(value, list):
            status[key], cut = _cut(value, most)
            truncated |= cut
    return Answer(status, truncated)


_NO_PROMPT: Final = "no such prompt or prompt version"


def _prompt_get(stores: ReadStores, params: PromptRefParams, most: int) -> Answer:
    from novafabric.registry.prompts import (  # noqa: PLC0415
        get_prompt_version,
        split_prompt_ref,
    )

    prompt_id, version = split_prompt_ref(params.ref)
    with _prompt_errors():
        return Answer(
            _registry_read(
                stores,
                lambda c: get_prompt_version(
                    prompt_id, version, conn=c, most_bytes=_MAX_PROMPT_BYTES
                ),
            )
        )


def _prompt_history(stores: ReadStores, params: PromptIdParams, most: int) -> Answer:
    from novafabric.registry.prompts import first_prompt_versions  # noqa: PLC0415

    def query(conn: sqlite3.Connection) -> Answer:
        records, more = first_prompt_versions(
            params.prompt_id, conn, most=most, most_bytes=MAX_RESPONSE_BYTES - _ENVELOPE_BYTES
        )
        kept, cut = _cut(records, most)
        return Answer(kept, more or cut)

    with _prompt_errors():
        return _registry_read(stores, query)


def _prompt_diff(stores: ReadStores, params: PromptDiffParams, most: int) -> Answer:
    from novafabric.registry.prompts import (  # noqa: PLC0415
        get_prompt_version,
        prompt_diff_record,
        split_prompt_ref,
    )

    refs = params.ref_a, params.ref_b
    with _prompt_errors():
        record_a, record_b = _registry_read(
            stores,
            lambda c: [
                get_prompt_version(
                    *split_prompt_ref(ref), conn=c, most_bytes=_MAX_PROMPT_BYTES
                )
                for ref in refs
            ],
        )
    difference = prompt_diff_record(*refs, record_a, record_b)
    truncated = False
    for key in ("added", "removed", "changed"):
        kept, cut = _cut(difference[key].items(), most)
        difference[key] = dict(kept)
        truncated |= cut
    return Answer(difference, truncated)


def _annotate_queue_list(stores: ReadStores, params: NoParams, most: int) -> Answer:
    from novafabric.eval.annotation_store import queue_summaries  # noqa: PLC0415

    return _registry_list(stores, most, lambda c, limit: queue_summaries(conn=c, limit=limit))


def _score_config_list(stores: ReadStores, params: ScoreConfigParams, most: int) -> Answer:
    from novafabric.eval.score_config_catalog import (  # noqa: PLC0415
        config_record,
        list_configs,
    )

    return _registry_list(
        stores,
        most,
        lambda c, limit: map(config_record, list_configs(params.all_versions, conn=c, limit=limit)),
    )


def _stored_card(stores: ReadStores, ref: str) -> EvalCard:
    from novafabric.eval.registry import (  # noqa: PLC0415
        EvalCardNotFoundError,
        EvalCardTooLargeError,
        get_card,
    )

    card_id, _, version = ref.rpartition("@")
    try:
        return _registry_read(
            stores,
            lambda c: get_card(card_id, version, conn=c, most_bytes=_MAX_STORED_RECORD_BYTES),
        )
    except EvalCardNotFoundError as exc:
        raise ReadNotFoundError("no eval card is registered as this") from exc
    except EvalCardTooLargeError as exc:
        raise ReadTooLargeError("the stored eval card is over the read limit") from exc


def _card_record(card: EvalCard) -> dict[str, Any]:
    return card.model_dump(mode="json", exclude_none=True)


def _card_show(stores: ReadStores, params: CardRefParams, most: int) -> Answer:
    return Answer(_card_record(_stored_card(stores, params.ref)))


def _card_for_reader(stores: ReadStores, record: Any) -> Any:
    shown = _for_reader(stores, record)
    if shown != record and "signature" in shown:
        shown["signature"] = REDACTED  # it would confirm a guess of what is withheld
    return shown


def _card_verify(stores: ReadStores, params: CardVerifyParams, most: int) -> Answer:
    from novafabric.eval.card import verification_record  # noqa: PLC0415

    # No key of this server is read: without one in the request, nothing is checked.
    key = None if params.trusted_key is None else _ed25519_key(params.trusted_key)
    card = _stored_card(stores, params.ref)
    return Answer(verification_record(params.ref, card, key))


def _verification_for_reader(stores: ReadStores, record: Any) -> Any:
    shown = _for_reader(stores, record)
    shown["ref"] = record["ref"]  # the caller's own words
    card = _card_record(_stored_card(stores, record["ref"]))
    if _for_reader(stores, card) != card:
        shown["digest"] = REDACTED
    return shown


def _score_config_get(stores: ReadStores, params: ScoreConfigRefParams, most: int) -> Answer:
    from novafabric.eval.score_config_catalog import (  # noqa: PLC0415
        ScoreConfigNotFoundError,
        ScoreConfigTooLargeError,
        config_record,
        resolve_config_ref,
    )

    try:
        config = _registry_read(
            stores,
            lambda c: resolve_config_ref(params.ref, conn=c, most_bytes=_MAX_STORED_RECORD_BYTES),
        )
    except ScoreConfigNotFoundError as exc:
        raise ReadNotFoundError("no score config is registered as this") from exc
    except ScoreConfigTooLargeError as exc:
        raise ReadTooLargeError("the stored score config is over the read limit") from exc
    return Answer(config_record(config))


def _score_config_show(stores: ReadStores, params: ScoreConfigNameParams, most: int) -> Answer:
    from novafabric.eval.score_config_catalog import (  # noqa: PLC0415
        ScoreConfigNotFoundError,
        config_history,
    )

    def query(conn: sqlite3.Connection) -> Answer:
        limit = _row_limit(most)
        kept, cut = _cut(config_history(params.name, conn=conn, limit=limit), most)
        return Answer(kept, cut or limit.cut)

    try:
        return _registry_read(stores, query)
    except ScoreConfigNotFoundError as exc:
        raise ReadNotFoundError("no score config is registered as this") from exc


def _prompt_list(stores: ReadStores, params: PromptListParams, most: int) -> Answer:
    from novafabric.registry.prompts import (  # noqa: PLC0415
        iter_prompt_summaries,
        iter_prompt_version_summaries,
    )

    def query(conn: sqlite3.Connection) -> Answer:
        too_large = incomplete = 0

        def left_out(_: str) -> None:
            nonlocal incomplete
            incomplete += 1

        options: dict[str, Any] = {
            "most_bytes": _MAX_PROMPT_BYTES,
            "check": partial(_check_time, stores),
            "incomplete": left_out,
        }
        if params.prompt_id is None:
            what = "prompt(s)"
            found = iter_prompt_summaries(conn, params.status, **options)
        else:
            what = "version(s)"
            found = iter_prompt_version_summaries(conn, params.prompt_id, params.status, **options)

        def listed() -> Iterator[dict[str, Any]]:
            nonlocal too_large
            for item in found:
                if item is None:
                    too_large += 1
                else:
                    yield item

        kept, cut = _cut(listed(), most)
        counted = (
            (too_large, "are over the size limit and are not listed"),
            (incomplete, "are incomplete records and are not listed"),
        )
        warnings = tuple(f"{number} {what} {why}" for number, why in counted if number)
        return Answer(kept, cut, warnings)

    with _prompt_errors():
        return _registry_read(stores, query)


def _hold_graph(conn: sqlite3.Connection) -> None:
    """Refuse a lineage graph that is over the limits, before any of it is loaded."""

    def one(sql: str) -> int:
        return int(conn.execute(sql).fetchone()[0])

    nodes = one("SELECT COUNT(*) FROM lineage_nodes")
    edges = one("SELECT COUNT(*) FROM lineage_edges")
    # Betweenness starts at every node of a graph of this size.
    over = (
        nodes > _MAX_GRAPH_NODES
        or edges > _MAX_GRAPH_EDGES
        or nodes * (nodes + edges) > _MAX_GRAPH_WORK
    )
    if not over:
        size = one(
            "SELECT COALESCE(SUM(LENGTH(CAST(payload || ref || kind AS BLOB))), 0) "
            "FROM lineage_nodes"
        ) + one("SELECT COALESCE(SUM(LENGTH(CAST(payload AS BLOB))), 0) FROM lineage_edges")
        over = size > _MAX_LOG_BYTES
    if over:
        raise ReadTooLargeError("the lineage graph is over the size that is reported on here")


def _insights(stores: ReadStores, params: InsightsParams, most: int) -> Answer:
    from novafabric.lineage._store import LineageStore  # noqa: PLC0415
    from novafabric.lineage.analytics.insights import build_insights_report  # noqa: PLC0415

    def query(conn: sqlite3.Connection) -> dict[str, Any]:
        _hold_graph(conn)
        report = build_insights_report(
            LineageStore.over(conn), top_n=params.top, check=partial(_check_time, stores)
        )
        return report.as_dict()

    record = _registry_read(stores, query)
    truncated = False
    members = []
    for community in record["communities"]:
        kept, cut = _cut(community, most)
        members.append(kept)
        truncated = truncated or cut
    record["communities"] = members
    answer = _cut_lists(
        record, most, "top_hubs", "articulation_points", "communities", "orphan_nodes"
    )
    return Answer(answer.result, truncated or answer.truncated)


def _insights_for_reader(stores: ReadStores, record: Any) -> Any:
    shown = _for_reader(stores, record)
    for key in ("top_hubs", "articulation_points"):
        for stored, hub in zip(record[key], shown[key]):
            if hub != stored:
                hub["node_id"] = REDACTED  # a digest of the ref
    return shown


def _pricing_show(stores: ReadStores, params: PricingParams, most: int) -> Answer:
    from novafabric.cost.pricing_catalog import (  # noqa: PLC0415
        load_merged_catalog,
        price_record,
        resolve_entry,
    )

    catalog = load_merged_catalog(cwd=stores.project, user_dir=stores.user_config)
    day = date.fromisoformat(params.at) if params.at else None
    resolved = resolve_entry(catalog, params.model_id, at=day)
    if resolved is None:
        raise ReadNotFoundError("no price catalog has a price for this model")
    skipped = len(catalog.warnings)
    return Answer(
        price_record(catalog, resolved),
        warnings=(f"{skipped} price catalog cannot be read and is not used",) if skipped else (),
    )


def _session_list(stores: ReadStores, params: NoParams, most: int) -> Answer:
    from novafabric.session.manifest import iter_sessions  # noqa: PLC0415

    # The scan, not the SQLite index that the command tries first: opening the index
    # creates its side files. The two list the same sessions.
    found = iter_sessions(
        stores.sessions, follow_links=False, max_bytes=_MAX_LOG_BYTES, quote_errors=False
    )
    read = list(itertools.islice(found, most))
    kept, cut = _cut((m.to_json_dict() for m in read if m is not None), most)
    more = cut or next(found, _END) is not _END
    return Answer(kept, more, _unreadable(read.count(None), "session"))


_END: Final = object()


def _run_directory(stores: ReadStores, run_id: str) -> Path:
    """The capsule directory of the run *run_id*, from the server's one resolver.

    It raises the :class:`~fastapi.HTTPException` that every run route answers with.
    """
    from novafabric.serve.capsule_access import resolve_capsule  # noqa: PLC0415

    if stores.capsules is None:
        raise ReadNotFoundError("this server has no capsule directory")
    return resolve_capsule(run_id, stores.capsules)


def _run_manifest(stores: ReadStores, run_id: str) -> Manifest:
    """``capsule.yaml`` of the run *run_id*, as the ``--capsule`` commands read it."""
    from novafabric.cli.hitl import CapsuleLoadError, read_manifest_dir  # noqa: PLC0415
    from novafabric.diff._engine import (  # noqa: PLC0415
        ComparisonTooLargeError,
        ReadLimits,
        manifest_reader,
    )
    from novafabric.serve.capsule_access import manifest_limits  # noqa: PLC0415

    directory = _run_directory(stores, run_id)
    read = None
    if limits := manifest_limits():
        values, depth, size = limits
        read = manifest_reader(
            ReadLimits(max_values=values, max_depth=depth, max_manifest_bytes=size)
        )
    try:
        return read_manifest_dir(directory, read)
    except ComparisonTooLargeError as exc:
        raise ReadLimitError("capsule.yaml is over the read limit") from exc
    except CapsuleLoadError as exc:
        # Its text names the directory: the answer is the router's fixed one.
        raise ValueError("capsule.yaml cannot be used") from exc


def _cut_lists(
    record: dict[str, Any], most: int, *keys: str, weigh: Callable[[Any], int] = _row_bytes
) -> Answer:
    """*record* with each list in *keys* cut as every list of an answer is."""
    truncated = False
    for key in keys:
        record[key], cut = _cut(record[key], most, weigh)
        truncated = truncated or cut
    return Answer(record, truncated)


def _consent_verify(stores: ReadStores, params: RunParams, most: int) -> Answer:
    from novafabric.cli.consent import consent_verify_record  # noqa: PLC0415
    from novafabric.hitl.consent import CONSENT_NOTICE, verify_consents  # noqa: PLC0415

    manifest = _run_manifest(stores, params.run_id)
    record = consent_verify_record(verify_consents(manifest.data), manifest)
    record["notice"] = CONSENT_NOTICE
    return _cut_lists(record, most, "verdicts", "defects")


def _hitl_context_verify(stores: ReadStores, params: RunParams, most: int) -> Answer:
    from novafabric.cli.hitl import (  # noqa: PLC0415
        NOTICE,
        CapsuleLoadError,
        context_verify_record,
        load_facet,
    )
    from novafabric.hitl.decision_context import verify_decision_contexts  # noqa: PLC0415

    manifest = _run_manifest(stores, params.run_id)
    try:
        load_facet(manifest.data)  # the command refuses a malformed thread first
    except CapsuleLoadError as exc:
        raise ValueError("capsule.yaml cannot be used") from exc
    record = context_verify_record(verify_decision_contexts(manifest.data))
    record["notice"] = NOTICE
    return _cut_lists(record, most, "verdicts", "defects", "duplicate_turn_ids")


def _refuse_unusable_facets(manifest: Manifest) -> None:
    """Refuse a ``facets`` that is not a mapping: damaged is not "nothing recorded"."""
    facets = manifest.data.get("facets")
    if facets is not None and not isinstance(facets, dict):
        raise ValueError("capsule.yaml cannot be used")


def _lab_of(stores: ReadStores, run_id: str) -> Any:
    """The declared lab provenance of the run; ``None`` when it recorded none."""
    from novafabric.science.lab import lab_from_capsule  # noqa: PLC0415
    from novafabric.science.provenance import ScienceProvenanceError  # noqa: PLC0415

    manifest = _run_manifest(stores, run_id)
    _refuse_unusable_facets(manifest)
    try:  # a ValueError is the router's fixed 422, which repeats no value
        return lab_from_capsule(manifest.data)
    except ScienceProvenanceError as exc:
        raise ValueError("capsule.yaml cannot be used") from exc


def _science_instrument_show(stores: ReadStores, params: RunParams, most: int) -> Answer:
    from novafabric.cli.science import instrument_show_record  # noqa: PLC0415

    record = instrument_show_record(_lab_of(stores, params.run_id))
    return _cut_lists(record, most, "instrument_provenance")


def _science_lab_show(stores: ReadStores, params: RunParams, most: int) -> Answer:
    from novafabric.cli.science import lab_show_record  # noqa: PLC0415

    record = lab_show_record(_lab_of(stores, params.run_id))
    return _cut_lists(record, most, "instrument_provenance")


def _science_lab_verify(stores: ReadStores, params: RunParams, most: int) -> Answer:
    from novafabric.cli.science import lab_verification_of, lab_verify_record  # noqa: PLC0415
    from novafabric.science.lab import lab_from_capsule  # noqa: PLC0415
    from novafabric.science.provenance import ScienceProvenanceError  # noqa: PLC0415

    manifest = _run_manifest(stores, params.run_id)
    _refuse_unusable_facets(manifest)
    try:  # a ValueError is the router's fixed 422, which repeats no value
        result = lab_verification_of(manifest.data, lab_from_capsule(manifest.data))
    except ScienceProvenanceError as exc:
        raise ValueError("capsule.yaml cannot be used") from exc
    record = lab_verify_record(result)
    if result is None:
        return Answer(record, False)
    return _cut_lists(
        record,
        most,
        "tampered_instruments",
        "unresolved_instrument_refs",
        "unreferenced_instruments",
        "calibrated_after_experiment",
    )


def _science_receipt_verify(stores: ReadStores, params: RunParams, most: int) -> Answer:
    from novafabric.cli.science import (  # noqa: PLC0415
        receipt_verification_of,
        receipt_verify_record,
    )
    from novafabric.science.provenance import ScienceProvenanceError  # noqa: PLC0415

    manifest = _run_manifest(stores, params.run_id)
    _refuse_unusable_facets(manifest)
    try:
        record = receipt_verify_record(receipt_verification_of(manifest.data))
    except ScienceProvenanceError as exc:
        raise ValueError("capsule.yaml cannot be used") from exc
    if "receipt_incomplete" not in record:
        return Answer(record, False)
    return _cut_lists(record, most, "receipt_incomplete")


#: Said when the reader of a frontier-safety facet withheld a stored value.
_WITHHELD = "Fields that looked like captured content were withheld."


def _frontier_facet(stores: ReadStores, run_id: str) -> tuple[str, Any, tuple[str, ...]]:
    """The run's directory, its frontier-safety facet (or ``None``) and the warnings."""
    from pydantic import ValidationError  # noqa: PLC0415

    from novafabric.frontier_safety import (  # noqa: PLC0415
        FACET_NAME,
        FrontierSafetyError,
        facet_from_capsule,
    )

    manifest = _run_manifest(stores, run_id)
    _refuse_unusable_facets(manifest)
    block = (manifest.data.get("facets") or {}).get(FACET_NAME)
    if block is not None and not isinstance(block, dict):
        raise ValueError("capsule.yaml cannot be used")  # damaged is not "nothing recorded"
    try:
        facet = facet_from_capsule(manifest.data)
    except (FrontierSafetyError, ValidationError) as exc:
        raise ValueError("capsule.yaml cannot be used") from exc
    withheld = facet is not None and bool(facet.withheld_fields())
    return str(manifest.capsule_dir), facet, (_WITHHELD,) if withheld else ()


def _safety_control_show(stores: ReadStores, params: ControlParams, most: int) -> Answer:
    from novafabric.cli.frontier_safety import control_show_record  # noqa: PLC0415
    from novafabric.frontier_safety import decisions_for_action  # noqa: PLC0415

    capsule, facet, warnings = _frontier_facet(stores, params.run_id)
    decisions = facet.all_control_decisions() if facet else ()
    if params.action is not None:
        decisions = decisions_for_action(decisions, params.action)
    record = control_show_record(capsule, decisions)
    record["control_decisions"], truncated = _cut(record["control_decisions"], most)
    return Answer(record, truncated, warnings)


def _safety_tripwire_list(stores: ReadStores, params: TripwireParams, most: int) -> Answer:
    from novafabric.cli.frontier_safety import tripwire_list_record  # noqa: PLC0415

    capsule, facet, warnings = _frontier_facet(stores, params.run_id)
    triggers = facet.all_tripwire_triggers() if facet else ()
    if params.framework is not None:
        triggers = tuple(t for t in triggers if t.framework == params.framework)
    record = tripwire_list_record(capsule, triggers)
    record["tripwire_triggers"], truncated = _cut(record["tripwire_triggers"], most)
    return Answer(record, truncated, warnings)


def _safety_signal_list(stores: ReadStores, params: SignalParams, most: int) -> Answer:
    from novafabric.cli.frontier_safety import signal_list_record  # noqa: PLC0415

    capsule, facet, warnings = _frontier_facet(stores, params.run_id)
    record = signal_list_record(capsule, facet, params.type)
    truncated = False
    for key in (
        "deception_signals",
        "sandbagging_records",
        "autonomy_attempts",
        "elicitation_records",
    ):
        if key in record:
            record[key], cut = _cut(record[key], most)
            truncated = truncated or cut
    return Answer(record, truncated, warnings)


def _embodied_of_run(stores: ReadStores, run_id: str) -> tuple[dict[str, Any], Any]:
    """The run's manifest and its ``facets.embodied``; ``None`` when it recorded none."""
    manifest = _run_manifest(stores, run_id)
    _refuse_unusable_facets(manifest)
    embodied = (manifest.data.get("facets") or {}).get("embodied")
    if embodied is not None and not isinstance(embodied, dict):
        raise ValueError("capsule.yaml cannot be used")  # damaged is not "nothing recorded"
    return manifest.data, embodied


def _embodied_record(record: dict[str, Any]) -> dict[str, Any]:
    """*record* as ``--json`` writes it: a recorded value JSON has no type for is text."""
    try:
        written: dict[str, Any] = json.loads(json.dumps(record, default=str))
    except TypeError as exc:  # a mapping key JSON cannot write
        raise ValueError("capsule.yaml cannot be used") from exc
    return written


def _embodied_object(stores: ReadStores, run_id: str, name: str) -> tuple[dict[str, Any], Any]:
    """The run's manifest and one recorded object of ``facets.embodied`` (or ``None``)."""
    data, embodied = _embodied_of_run(stores, run_id)
    return data, None if embodied is None else embodied.get(name)


def _embodied_odd_show(stores: ReadStores, params: RunParams, most: int) -> Answer:
    from novafabric.cli.embodied import (  # noqa: PLC0415
        embodied_record_errors,
        not_recorded_record,
        odd_show_record,
    )
    from novafabric.embodied import OddConformance  # noqa: PLC0415

    _data, raw = _embodied_object(stores, params.run_id, "odd")
    if raw is None:
        return Answer(not_recorded_record(), False)
    try:  # the command prints the refused value with its error; an answer repeats none
        record = _embodied_record(odd_show_record(OddConformance.model_validate(raw)))
    except embodied_record_errors() as exc:
        raise ValueError("capsule.yaml cannot be used") from exc
    record["odd"]["excursions"], truncated = _cut(record["odd"].get("excursions", []), most)
    return Answer(record, truncated)


def _embodied_sim2real_show(stores: ReadStores, params: RunParams, most: int) -> Answer:
    from novafabric.cli.embodied import (  # noqa: PLC0415
        embodied_record_errors,
        not_recorded_record,
        sim2real_show_record,
    )
    from novafabric.embodied import Sim2RealLineage  # noqa: PLC0415

    _data, raw = _embodied_object(stores, params.run_id, "sim2real")
    if raw is None:
        return Answer(not_recorded_record(), False)
    try:
        record = sim2real_show_record(Sim2RealLineage.model_validate(raw))
        return Answer(_embodied_record(record), False)
    except embodied_record_errors() as exc:
        raise ValueError("capsule.yaml cannot be used") from exc


def _embodied_sim2real_verify(stores: ReadStores, params: RunParams, most: int) -> Answer:
    from novafabric.cli.embodied import (  # noqa: PLC0415
        embodied_record_errors,
        not_recorded_record,
        sim2real_report_of,
        sim2real_verify_record,
    )
    from novafabric.embodied import Sim2RealLineage  # noqa: PLC0415

    data, raw = _embodied_object(stores, params.run_id, "sim2real")
    if raw is None:
        return Answer(not_recorded_record(verify=True), False)
    try:  # no local file is re-hashed: a server takes no path from a browser
        report = sim2real_report_of(Sim2RealLineage.model_validate(raw), data, {})
        record = _embodied_record(sim2real_verify_record(report))
    except embodied_record_errors() as exc:
        raise ValueError("capsule.yaml cannot be used") from exc
    return _cut_lists(record, most, "findings")


def _embodied_teleop_list(stores: ReadStores, params: TeleopParams, most: int) -> Answer:
    from novafabric.cli.embodied import (  # noqa: PLC0415
        embodied_record_errors,
        not_recorded_record,
        teleop_handoffs_of,
        teleop_list_record,
    )

    _data, raw = _embodied_object(stores, params.run_id, "teleop")
    if raw is None:
        return Answer(not_recorded_record(), False)
    try:
        record = _embodied_record(teleop_list_record(teleop_handoffs_of(raw), params.direction))
    except embodied_record_errors() as exc:
        raise ValueError("capsule.yaml cannot be used") from exc
    return _cut_lists(record, most, "handoffs", "findings")


def _embodied_timing_show(stores: ReadStores, params: RunParams, most: int) -> Answer:
    from novafabric.cli.embodied import (  # noqa: PLC0415
        embodied_record_errors,
        not_recorded_record,
        timing_entries_of,
        timing_findings_of,
        timing_show_record,
    )

    _data, embodied = _embodied_of_run(stores, params.run_id)
    raw = None if embodied is None else embodied.get("timing")
    if raw is None:
        return Answer(not_recorded_record(), False)
    try:
        entries = timing_entries_of(raw)
        findings = timing_findings_of(entries, embodied)
        record = _embodied_record(timing_show_record(entries, findings))
    except embodied_record_errors() as exc:
        raise ValueError("capsule.yaml cannot be used") from exc
    return _cut_lists(record, most, "timing", "findings")


def _embodied_trajectory_verify(stores: ReadStores, params: RunParams, most: int) -> Answer:
    from novafabric.cli.embodied import (  # noqa: PLC0415
        trajectory_hops_of,
        trajectory_verify_record,
    )
    from novafabric.embodied import (  # noqa: PLC0415
        BoundaryPayloadError,
        InvalidReferenceError,
        InvalidTimestampError,
        RawPayloadRejectedError,
        walk_trajectory,
    )

    _data, raw = _embodied_object(stores, params.run_id, "trajectory")
    if raw is None:
        return Answer(trajectory_verify_record(None), False)
    try:  # the command prints the refused value with its error; an answer repeats none
        report = walk_trajectory(trajectory_hops_of(raw))
    except (
        BoundaryPayloadError,
        InvalidReferenceError,
        InvalidTimestampError,
        RawPayloadRejectedError,
        TypeError,
        ValueError,
    ) as exc:
        raise ValueError("capsule.yaml cannot be used") from exc
    return _cut_lists(trajectory_verify_record(report), most, "findings")


def _model_chain_verify(stores: ReadStores, params: RunParams, most: int) -> Answer:
    from novafabric.cli.model import chain_report_of, chain_report_record  # noqa: PLC0415

    manifest = _run_manifest(stores, params.run_id)
    record = chain_report_record(chain_report_of(manifest.data))
    return _cut_lists(record, most, "chain", "findings", "not_checked")


_NO_PRESERVATION: Final = "this run has no facets.preservation anchor"


def _preservation_verify(
    stores: ReadStores, params: RunParams, most: int, check: str, *lists: str
) -> Answer:
    """``reseal verify`` or ``ltv verify`` (*check*) of the run's preservation facet."""
    from novafabric.cli import preservation as cli  # noqa: PLC0415
    from novafabric.preservation.anchor import (  # noqa: PLC0415
        PreservationError,
        PreservationFacet,
    )
    from novafabric.preservation.reseal import (  # noqa: PLC0415
        LtvVerification,
        ResealVerification,
    )

    facets = _run_manifest(stores, params.run_id).data.get("facets")
    block = facets.get("preservation") if isinstance(facets, dict) else None
    if block is None:
        raise ReadNotFoundError(_NO_PRESERVATION)
    verification: ResealVerification | LtvVerification
    try:  # a ValueError is the router's fixed 422, which repeats no value
        facet = PreservationFacet.model_validate(block)
        if check == "reseal":
            verification = cli.reseal_verification_of(facet)
        else:
            verification = cli.ltv_verification_of(facet)
    except PreservationError as exc:
        raise ValueError("capsule.yaml cannot be used") from exc
    return _cut_lists(cli.verification_record(verification), most, *lists)


def _preservation_reseal_verify(stores: ReadStores, params: RunParams, most: int) -> Answer:
    return _preservation_verify(stores, params, most, "reseal", "scheme_migrations", "findings")


def _preservation_ltv_verify(stores: ReadStores, params: RunParams, most: int) -> Answer:
    return _preservation_verify(stores, params, most, "ltv", "findings")


def _trust_path_verify(
    stores: ReadStores, params: TrustPathVerifyParams, most: int
) -> Answer:
    from novafabric.cli.trust_path import verify_outcome, verify_record  # noqa: PLC0415

    manifest = _run_manifest(stores, params.run_id)
    report, failure = verify_outcome(
        manifest.data,
        pins=[_pinned_anchor(pin.org, pin.public_key) for pin in params.anchors],
        max_depth=params.max_depth,
        revoked=params.revoked,
        strict_depth=params.strict_depth,
    )
    # A walk that fails is the answer asked for, not a refused request.
    directory = _run_directory(stores, params.run_id)
    return Answer(verify_record(directory, report, failure))


#: The evidence streams and chains of one run that are read, together.
_MAX_LEDGER_BYTES: Final = 64 * 1024 * 1024


def _ledger_status(stores: ReadStores, params: RunParams, most: int) -> Answer:
    from novafabric._capsule_fs import CapsuleEntryError  # noqa: PLC0415
    from novafabric.cli.ledger import (  # noqa: PLC0415
        ledger_status_row,
        ledger_status_streams,
    )

    directory = _run_directory(stores, params.run_id)
    streams = ledger_status_streams(directory)
    shown = streams[:most]
    # A chain is built whole, an object for each record: every stream is held to the
    # limits of ``ledger verify`` before the first one is built.
    budget = _LedgerBudget(stores, directory)
    for stream in shown:
        budget.take(stream)
    rows = []
    try:
        for stream in shown:
            _check_time(stores)
            rows.append(ledger_status_row(directory, stream))
    except CapsuleEntryError as exc:  # a link or special file below the top level
        raise ValueError("a ledger file cannot be used") from exc
    answer = _cut_lists({"streams": rows}, most, "streams")
    return replace(answer, truncated=answer.truncated or len(streams) > most)


#: The largest ``redaction_manifest.json`` that is read.
_MAX_REDACTION_BYTES: Final = MAX_RESPONSE_BYTES


def _pii_status(stores: ReadStores, params: RunParams, most: int) -> Answer:
    from novafabric._capsule_fs import (  # noqa: PLC0415
        CapsuleEntryError,
        CapsuleFileTooLargeError,
        read_capsule_text,
    )
    from novafabric._sqlite_snapshot import SnapshotTooLargeError  # noqa: PLC0415
    from novafabric._stored_record import StoredRecordError  # noqa: PLC0415
    from novafabric.compliance.pii.manifest import RedactionManifest  # noqa: PLC0415
    from novafabric.pii.dek.store import read_subjects_without_writing  # noqa: PLC0415
    from novafabric.pii.status import report_of, with_not_erased  # noqa: PLC0415

    directory = _run_directory(stores, params.run_id)
    if stores.keys is None:
        raise ReadNotFoundError("this server has no key store location")
    try:  # not an "or none" reader: a refused manifest must not read as no manifest
        text: str | None = read_capsule_text(
            directory,
            "redaction_manifest.json",
            operation="nova pii status",
            max_bytes=_MAX_REDACTION_BYTES,
            errors="strict",
        )
    except FileNotFoundError:
        text = None
    except CapsuleFileTooLargeError as exc:
        raise RedactionLimitError from exc
    except CapsuleEntryError as exc:
        raise ValueError("redaction_manifest.json cannot be used") from exc
    # A ValueError (not JSON, not a manifest) is the router's fixed 422.
    manifest = None if text is None else RedactionManifest.model_validate_json(text)
    pepper = os.environ.get("NOVA_PII_PEPPER", "")
    try:
        report = report_of(
            directory.name,
            directory,
            manifest,
            dek_db_path=stores.keys,
            pepper=pepper.encode("utf-8") if pepper else None,
            read_subjects=partial(read_subjects_without_writing, deadline=stores.deadline),
        )
    except StoredRecordError as exc:
        raise ValueError("the key store cannot be used") from exc
    except SnapshotTooLargeError as exc:  # raised at a limit of 0 bytes: any copy
        raise KeyStoreBusyError from exc
    report = with_not_erased(report)
    unset = {"not_erased"} if report.not_erased is None else None
    record = report.model_dump(mode="json", exclude=unset)
    lists = [key for key in ("subjects", "fields", "not_erased") if key in record]
    return _cut_lists(record, most, *lists)


def _view_list(stores: ReadStores, params: NoParams, most: int) -> Answer:
    from novafabric.views import count_view_files, list_views, view_summary  # noqa: PLC0415

    files = count_view_files(stores.views)
    views, _ = list_views(stores.views, most=most)
    kept, cut = _cut(map(view_summary, views), most)
    unreadable = max(0, min(files, most) - len(views))
    return Answer(kept, cut or files > most, _unreadable(unreadable, "view file"))


def _hold_log(path: Path) -> int:
    """Refuse a log over the read limit before it is read; its size, 0 if there is none."""
    try:
        size = os.lstat(path).st_size
    except FileNotFoundError:
        return 0
    if size > _MAX_LOG_BYTES:
        raise ReadTooLargeError("a log of this run is over the read limit")
    return size


def _log_over_the_limit(path: Path) -> bool:
    """True when the log at *path* is over the size a console read takes of one."""
    try:
        return os.lstat(path).st_size > _MAX_LOG_BYTES
    except (FileNotFoundError, NotADirectoryError):
        return False


def _hold_run_size(stores: ReadStores, directory: Path) -> None:
    """Refuse a run whose files are together too large to read them all."""
    total = 0
    for root, _directories, files in os.walk(directory):  # follows no link
        for name in files:
            _check_time(stores)
            total += os.lstat(os.path.join(root, name)).st_size
            if total > _MAX_HASHED_BYTES:
                raise ReadTooLargeError("this run is over the size that is read whole")


#: Said where the command writes to stderr that the seal does not verify.
_SEAL_BROKEN: Final = "the seal of this run does not verify"


def _seal_warnings(stores: ReadStores, directory: Path) -> tuple[str, ...]:
    from novafabric.capsule._manifest_write import is_sealed  # noqa: PLC0415
    from novafabric.eval import score_store  # noqa: PLC0415

    if is_sealed(directory):
        _hold_run_size(stores, directory)  # to verify a seal is to read every sealed file
    _check_time(stores)  # the verification itself cannot be stopped part way
    return (_SEAL_BROKEN,) if score_store.broken_seal_message(directory) else ()


def _annotate_queue_show(stores: ReadStores, params: QueueParams, most: int) -> Answer:
    from novafabric.eval.annotation_queue import QueueNotFoundError  # noqa: PLC0415
    from novafabric.eval.annotation_store import queue_record  # noqa: PLC0415

    def query(conn: sqlite3.Connection) -> tuple[dict[str, Any], bool]:
        limit = _row_limit(most)
        return queue_record(params.queue_ref, conn=conn, limit=limit), limit.cut

    try:
        record, more = _registry_read(stores, query)
    except QueueNotFoundError as exc:
        raise ReadNotFoundError("no annotation queue has this id or name") from exc
    record["items"], cut = _cut(record["items"], most)
    return Answer(record, more or cut)


def _shown_comments(
    comments: list[Comment], subject: str, params: CommentListParams, most: int
) -> tuple[list[dict[str, Any]], bool]:
    from novafabric.capsule.comments import comment_record, select_comments  # noqa: PLC0415

    selected = select_comments(comments, subject, show_all=params.all_records)
    return _cut(map(comment_record, selected), most)


def _comment_list(stores: ReadStores, params: CommentListParams, most: int) -> Answer:
    from novafabric._capsule_fs import CapsuleEntryError  # noqa: PLC0415
    from novafabric.capsule.comments import (  # noqa: PLC0415
        COMMENTS_FILENAME,
        capsule_subject_digest,
        read_comments,
    )
    from novafabric.cli._capsule_check import unusable_seal_problem  # noqa: PLC0415
    from novafabric.registry import asset_comments  # noqa: PLC0415

    subject = params.subject
    if subject.startswith("asset://"):

        def query(conn: sqlite3.Connection) -> tuple[list[Comment], bool]:
            limit = _row_limit(most)
            return asset_comments.read_comments(conn, subject, limit=limit), limit.cut

        comments, more = _registry_read(stores, query)
        records, cut = _shown_comments(comments, subject, params, most)
        return Answer(records, more or cut)

    directory = _run_directory(stores, params.run_id or subject)
    _hold_manifests(directory)  # before the seal check reads it
    if unusable_seal_problem(directory) is not None:  # the command exits here too
        raise ValueError("the seal of this run cannot be read")
    warnings = _seal_warnings(stores, directory)
    _hold_log(directory / COMMENTS_FILENAME)
    if not subject.startswith("sha256:"):
        _hold_run_size(stores, directory)
        try:
            subject = capsule_subject_digest(directory, check=partial(_check_time, stores))
        except CapsuleEntryError as exc:  # a link in the run: it has no digest
            raise ValueError("this run cannot be addressed by a digest") from exc
    comments = read_comments(directory / COMMENTS_FILENAME)
    records, cut = _shown_comments(comments, subject, params, most)
    return Answer(records, cut, warnings)


def _run_scores(
    stores: ReadStores, directory: Path, account: Callable[[int], None] | None = None
) -> list[Score]:
    """Every score of the run in *directory*: its own log, then the server's score store.

    *account* is given the size of those logs together, and may refuse them unread.
    """
    from novafabric.eval.score_store import capsule_scores, stored_score_files  # noqa: PLC0415
    from novafabric.eval.scores import SCORES_FILENAME  # noqa: PLC0415

    size = _hold_log(directory / SCORES_FILENAME)
    for name in stored_score_files(directory)[1]:
        size += _hold_log(stores.data_home / name)
    if account is not None:
        account(size)
    try:
        return capsule_scores(directory, stores.data_home)
    except ValueError as exc:  # its text quotes the damaged line, so the log gets neither
        kind = f"{type(exc).__name__}: {getattr(exc, 'record', 'a score log')}"
        raise ValueError("a score log cannot be used") from _StoredErrorKind(kind)


def _compared_scores(stores: ReadStores) -> Callable[[str], list[Score]]:
    """The scores of each run a comparison names: read once, and held to one total.

    A record may name one run in more than one way.
    """
    by_run: dict[Path, list[Score]] = {}
    total = 0

    def account(size: int) -> None:
        nonlocal total
        total += size
        if total > _MAX_COMPARED_BYTES:
            raise ReadTooLargeError(
                "the score logs of these experiments are together over the read limit"
            )

    def scores_of(capsule_ref: str) -> list[Score]:
        directory = _recorded_run(stores, capsule_ref)
        if directory not in by_run:
            by_run[directory] = _run_scores(stores, directory, account)
        return by_run[directory]

    return scores_of


def _eval_score_list(stores: ReadStores, params: ScoreListParams, most: int) -> Answer:
    from novafabric.eval.scores import (  # noqa: PLC0415
        ScoreSource,
        effective_scores,
        imported_human_note,
        score_records,
    )

    directory = _run_directory(stores, params.run_id)
    _hold_manifests(directory)  # before the seal check reads it
    warnings = _seal_warnings(stores, directory)
    source = ScoreSource(params.source) if params.source else None
    scores = _run_scores(stores, directory)
    imported = sum(
        s.imported and s.source is ScoreSource.HUMAN
        for s in effective_scores(scores)
        if source is None or s.source is source
    )
    if imported:  # the records say `human`; the list must not read as reviews made here
        warnings = (*warnings, imported_human_note(imported))
    records, cut = _cut(score_records(scores, source), most)
    return Answer(records, cut, warnings)


@contextmanager
def _experiment_errors() -> Iterator[None]:
    """The errors of the experiment store, with sentences that quote nothing stored.

    Neither does what is logged: the error of the store, with its causes, can hold text of
    the record, so the log gets its class and the name of a damaged record's file.
    """
    from novafabric.eval import experiment, experiment_compare  # noqa: PLC0415

    said: dict[type[Exception], str] = {
        experiment_compare.DatasetMismatchError: (
            "the two experiments did not run the same pinned dataset"
        ),
        experiment_compare.MetricTypeMismatchError: (
            "the metric is not of one comparable type in the two experiments"
        ),
        experiment_compare.DuplicateItemError: "an experiment records one item twice",
        experiment_compare.ScoreEvidenceMissingError: (
            "a score an experiment records is not in the run it names"
        ),
        experiment_compare.AmbiguousScoreError: "an item has two scores for the metric",
        experiment_compare.NoPairedObservationsError: (
            "no item has a value for the metric in both experiments"
        ),
    }
    try:
        yield
    except experiment.ExperimentNotFoundError as exc:
        raise ReadNotFoundError("no experiment has this id") from exc
    except experiment.ExperimentTooLargeError as exc:
        raise ReadTooLargeError("an experiment record is over the read limit") from exc
    except experiment.ExperimentError as exc:
        why = said.get(type(exc), "an experiment record cannot be used")
        kind = type(exc).__name__
        if isinstance(exc, experiment.ExperimentRecordError):
            kind = f"{kind}: {exc.record}"
        raise ReadUnusableError(why) from _StoredErrorKind(kind)


def _experiment_list(stores: ReadStores, params: NoParams, most: int) -> Answer:
    from novafabric.eval.experiment import (  # noqa: PLC0415
        experiment_record,
        iter_stored_experiments,
    )

    unreadable = 0

    def records() -> Iterator[dict[str, Any]]:
        nonlocal unreadable
        _check_time(stores)
        for found in iter_stored_experiments(stores.experiments, most_bytes=_MAX_LOG_BYTES):
            if found is None:
                unreadable += 1
            else:
                yield experiment_record(found)
            _check_time(stores)  # before the next record is read

    with _experiment_errors():
        kept, cut = _cut(records(), most)
    kept.sort(key=lambda record: record["created_at"])  # oldest first, as the command
    return Answer(kept, cut, _unreadable(unreadable, "experiment file(s)"))


def _experiment_show(stores: ReadStores, params: ExperimentParams, most: int) -> Answer:
    from novafabric.eval.experiment import (  # noqa: PLC0415
        experiment_record,
        load_stored_experiment,
    )

    with _experiment_errors():
        found = load_stored_experiment(
            params.experiment_id, stores.experiments, most_bytes=_MAX_LOG_BYTES
        )
    return _cut_lists(experiment_record(found), most, "runs", "aggregate")


def _recorded_run(stores: ReadStores, capsule_ref: str) -> Path:
    """The run an experiment record names, if it is one of the server's own.

    The record says where the run was. That location is not opened: the run of that name
    in the capsule directory is, and only when both mean the same directory.
    """
    refusal = "a run this experiment records is not in this server's capsule directory"
    try:
        directory = _run_directory(stores, Path(capsule_ref).name)
    except HTTPException as exc:
        if exc.status_code == 409:  # it changed while it was read
            raise
        # Its text holds the name the record gives, so the log gets the status only.
        raise ReadUnusableError(refusal) from _StoredErrorKind(f"HTTP {exc.status_code}")
    except ReadNotFoundError as exc:
        raise ReadUnusableError(refusal) from exc
    # A relative location is relative to where the command ran: the project.
    if os.path.realpath(stores.project / capsule_ref) != os.path.realpath(directory):
        raise ReadUnusableError(refusal)
    return directory


def _experiment_compare(stores: ReadStores, params: CompareParams, most: int) -> Answer:
    from novafabric.eval.experiment import (  # noqa: PLC0415
        Experiment,
        load_stored_experiment,
    )
    from novafabric.eval.experiment_compare import compare_experiments  # noqa: PLC0415

    def load(experiment_id: str) -> Experiment:
        _check_time(stores)
        return load_stored_experiment(
            experiment_id, stores.experiments, most_bytes=_MAX_LOG_BYTES
        )

    with _experiment_errors():
        baseline, candidate = load(params.baseline), load(params.candidate)
        if max(len(baseline.runs), len(candidate.runs)) > MAX_LISTED_ROWS:
            raise ReadTooLargeError("an experiment has more items than are compared here")
        comparison = compare_experiments(
            baseline,
            candidate,
            metric=params.metric,
            p0=params.p0,
            p1=params.p1,
            alpha=params.alpha,
            beta=params.beta,
            scores_of=_compared_scores(stores),
            check=partial(_check_time, stores),
        )
    answer = _cut_lists(comparison.model_dump(mode="json"), most, "per_item")
    return replace(answer, warnings=(*answer.warnings, *comparison.score_caveats))


@contextmanager
def _jobs_errors() -> Iterator[None]:
    from novafabric.jobs.readonly import JobsDbUnreadable  # noqa: PLC0415

    try:
        yield
    except JobsDbUnreadable as exc:
        raise ReadUnusableError("the jobs database cannot be read") from exc


def _jobs_list(stores: ReadStores, params: JobListParams, most: int) -> Answer:
    from novafabric.jobs.models import JobState  # noqa: PLC0415
    from novafabric.jobs.readonly import jobs_record, read_jobs  # noqa: PLC0415

    if database_is_absent(stores.jobs):
        return Answer(jobs_record(stores.jobs, [], present=False))

    def query(conn: sqlite3.Connection) -> Any:
        return read_jobs(
            stores.jobs,
            state=JobState(params.state) if params.state else None,
            kind=params.kind,
            tenant_id=params.tenant,
            conn=conn,
            row_limit=_row_limit(min(params.limit, most)),
        )

    with _jobs_errors():
        jobs, more = read_registry(stores.jobs, (), query, deadline=stores.deadline)
    record = jobs_record(stores.jobs, jobs, truncated=more)
    record["jobs"], cut = _cut(record["jobs"], most)
    record.update(count=len(record["jobs"]), truncated=more or cut)
    return Answer(record, more or cut)


def _jobs_status(stores: ReadStores, params: JobParams, most: int) -> Answer:
    from novafabric.jobs.readonly import job_record, read_job  # noqa: PLC0415

    def query(conn: sqlite3.Connection) -> tuple[Job | None, bool]:
        limit = _row_limit(1)
        return read_job(stores.jobs, params.job_id, conn=conn, row_limit=limit), limit.cut

    job, over = None, False
    if not database_is_absent(stores.jobs):
        with _jobs_errors():
            job, over = read_registry(stores.jobs, (), query, deadline=stores.deadline)
    if over:
        raise ReadTooLargeError("this job is stored in more than is sent")
    if job is None:
        raise ReadNotFoundError("no job has this id")
    return Answer(job_record(job))
# ---------------------------------------------------------------------------
# Search, trend, one session, one view and the MCP server card
# ---------------------------------------------------------------------------


def _searched(value: str) -> str:
    if not value.strip():
        raise ValueError("a search needs a text")
    return value


class SearchParams(_Params):
    text: Annotated[_Text, AfterValidator(_searched)] = Field(
        description="Words that must all be in a run; a trailing * makes a prefix"
    )
    limit: int = Field(default=20, ge=1, le=200, description="The most runs")
    since: _Text | None = None
    until: _Text | None = None
    status: _Text | None = None
    stream: (
        Literal["model-call-messages", "tool-call-arguments", "trace", "capsule-yaml"] | None
    ) = None


class SessionParams(_Params):
    session_id: str = Field(pattern=r"^[0-7][0-9A-HJKMNP-TV-Z]{25}$")


class ViewParams(_Params):
    name: _Text = Field(description="The id or the name of a saved view")


class TrendParams(_Params):
    metric: _Text = Field(description="cost, latency, or score:<name>")
    group_by: Literal["day", "week", "asset"] = "day"
    since: _Text | None = None
    until: _Text | None = None
    stat: Literal["p50", "p95", "p99", "mean"] | None = None
    view: _Text | None = None

    @model_validator(mode="after")
    def _answerable(self) -> TrendParams:
        from novafabric.trend import TrendUsageError  # noqa: PLC0415
        from novafabric.trend.report import check_trend_request  # noqa: PLC0415

        try:
            check_trend_request(
                metric=self.metric,
                group_by=self.group_by,
                since=self.since,
                until=self.until,
                stat=self.stat,
                now=datetime.now(timezone.utc),
            )
        except TrendUsageError as exc:
            raise ValueError(str(exc)) from exc
        return self


def _web_address(value: str) -> str:
    parts = urlsplit(value)
    if not value.isprintable() or " " in value:
        raise ValueError("an http or https address is expected")
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("an http or https address is expected")
    return value


class CardParams(_Params):
    base_url: Annotated[str, Field(max_length=_MAX_TEXT), AfterValidator(_web_address)] | None = (
        Field(default=None, description="The public address the card names; it is not opened")
    )


def _check_time(stores: ReadStores) -> None:
    if stores.deadline is not None and time.monotonic() > stores.deadline:
        raise TimeoutError


#: A recorded location: ``[<path>@]sha256:<hex>``.
_REFERENCE: Final = re.compile(r"(?s)(.*?)(@?sha256:[0-9a-f]{64})?")


def _as_recorded(value: str) -> str:
    """A location of the server's: ``path_fields`` shortens it."""
    return value


def _reference_for_reader(value: str) -> str:
    """A recorded location with its own name cleaned; ``name_fields`` then shows that."""
    matched = _REFERENCE.fullmatch(value)
    if matched is None:
        return clean_text(value)
    location, digest = matched[1], matched[2] or ""
    cut = max(location.rfind("/"), location.rfind("\\")) + 1
    return location[:cut] + clean_text(location[cut:]) + digest


def _for_reader(
    stores: ReadStores, record: Any, *, at: Mapping[Position, Callable[[str], str]] | None = None
) -> Any:
    """*record*, which a user wrote, as a role below ``admin`` gets it."""
    return clean_record(record, at=at, check=lambda: _check_time(stores))


def _trend_view_for_reader(stores: ReadStores, view_id: str) -> str:
    from novafabric.views.errors import ViewError  # noqa: PLC0415
    from novafabric.views.store import read_view_file, resolve_view_file  # noqa: PLC0415

    try:
        path = resolve_view_file(
            view_id,
            stores.views,
            most=MAX_LISTED_ROWS,
            on_file=lambda: _check_time(stores),
        )
        return shown_view_id(view_id, read_view_file(path).name)
    except ViewError:  # gone or changed since the report was made: the name is not known
        return REDACTED


def _trend_for_reader(stores: ReadStores, record: Any) -> Any:
    # What a user wrote in a report: the saved view's id and its predicates.
    shown = dict(record)
    if "view" in record:
        shown["view"] = _trend_view_for_reader(stores, record["view"])
    if "filters" in record:
        shown["filters"] = _for_reader(stores, record["filters"])
    return shown


def _view_for_reader(stores: ReadStores, record: Any) -> Any:
    from novafabric.views.model import view_definition  # noqa: PLC0415

    shown = _for_reader(stores, record, at=_VIEW_PLACES)
    view = record["view"]
    view_id = shown_view_id(view["view_id"], view["name"])
    if view_id != view["view_id"]:
        shown["view"]["view_id"] = view_id
        shown["path"] = REDACTED  # the file is named after the id
    check = partial(_check_time, stores)
    if not shows_all(view_definition(record["view"]), shown["view"], check=check):
        shown["view_hash"] = REDACTED  # it would confirm a guess of what is withheld
    return shown


def _view_list_for_reader(stores: ReadStores, record: Any) -> Any:
    from novafabric.views import list_views, view_hash  # noqa: PLC0415
    from novafabric.views.model import view_definition  # noqa: PLC0415

    # A summary leaves the query out, so which hashes may be shown is read off the files.
    views, _ = list_views(stores.views, most=MAX_LISTED_ROWS)
    whole = set()
    for view in views:
        definition = view_definition(view.to_document())
        if _for_reader(stores, definition) == definition:
            whole.add(view_hash(view))
    shown = _for_reader(stores, record)
    for stored, item in zip(record, shown):
        item["view_id"] = shown_view_id(stored["view_id"], stored["name"])
        if item["view_hash"] not in whole:
            item["view_hash"] = REDACTED
    # The stored order is that of the stored ids, so it would place a withheld one.
    shown.sort(key=lambda item: item["view_id"])
    return shown


#: Where a record holds a location, and what is done there in place of the cleaning.
_SESSION_PLACES: Final[dict[Position, Callable[[str], str]]] = {
    ("members", "*", "capsule_dir"): _as_recorded,
    ("members", "*", "member", "capsule_ref"): _reference_for_reader,
    ("session", "member_runs", "*", "capsule_ref"): _reference_for_reader,
}
_SESSION_LIST_PLACES: Final[dict[Position, Callable[[str], str]]] = {
    ("*", "member_runs", "*", "capsule_ref"): _reference_for_reader,
}
_VIEW_PLACES: Final[dict[Position, Callable[[str], str]]] = {("path",): _as_recorded}


#: In a record of evaluation, review or jobs, the maps that a tool or a job fills.
_RECORD_MAPS: Final = frozenset({"extensions", "payload", "result"})
#: A record's own digest of what it holds.
_RECORD_HASHES: Final = ("content_hash", "content_digest")


def _for_record_reader(stores: ReadStores, record: Any) -> Any:
    """A record of evaluation, review or jobs, or a list of them, below ``admin``.

    A record that something was withheld from shows no digest of itself: the digest
    would confirm a guess of what is withheld.
    """
    return _record_without_user_text(record, partial(_check_time, stores))


def _record_without_user_text(record: Any, check: Callable[[], None] | None) -> Any:
    shown = clean_record(record, maps=_RECORD_MAPS, check=check)
    listed = isinstance(record, list)
    for stored, cleaned in zip(record, shown) if listed else [(record, shown)]:
        if cleaned != stored:
            cleaned.update({name: REDACTED for name in _RECORD_HASHES if name in cleaned})
    return shown


def without_run_text(report: dict[str, Any]) -> dict[str, Any]:
    """A replay report with only NovaFabric's own words where the run's text can be.

    The error of an aborted replay is also the reason of its verdict, and can be that
    of a divergence or a check: what counts as the run's text is the report's own rule.
    """
    from novafabric.replay._result import _RUN_TEXT_FIELDS, _is_own_value  # noqa: PLC0415

    def walk(path: str, value: Any) -> Any:
        if isinstance(value, str):
            return value if _is_own_value(path, value) else REDACTED
        if isinstance(value, dict):
            return {key: walk(f"{path}.{key}", item) for key, item in value.items()}
        if isinstance(value, list):
            return [walk(f"{path}[{index}]", item) for index, item in enumerate(value)]
        return value

    return {
        name: walk(name, value) if name in _RUN_TEXT_FIELDS else value
        for name, value in report.items()
    }


def _for_job_reader(stores: ReadStores, record: Any) -> Any:
    return job_for_reader(record, check=partial(_check_time, stores))


def job_for_reader(record: Any, *, check: Callable[[], None] | None = None) -> Any:
    """A job, or the list of them, below ``admin``.

    The ``error`` of a job is the text of what was raised. It can be a traceback, which
    no rule cleans reliably (a path with a space keeps its tail, prose passes), so it is
    withheld whole. The report of a replay says it again, and is held to the same.
    """

    def held(job: dict[str, Any]) -> dict[str, Any]:
        shown = job if job["error"] is None else {**job, "error": REDACTED}
        result = shown.get("result")
        if isinstance(result, dict) and isinstance(result.get("report"), dict):
            report = without_run_text(result["report"])
            shown = {**shown, "result": {**result, "report": report}}
        return shown

    if "jobs" in record:
        record = {**record, "jobs": [held(job) for job in record["jobs"]]}
    else:
        record = held(record)
    return _record_without_user_text(record, check)


def _search(stores: ReadStores, params: SearchParams, most: int) -> Answer:
    from novafabric.query.content_index import (  # noqa: PLC0415
        PartialRuns,
        fts5_available,
        has_content_index,
        partly_indexed_runs,
        search_content,
        search_record,
        time_limit,
    )
    from novafabric.registry.runs_cache import ensure_runs_cache  # noqa: PLC0415

    if not fts5_available():
        raise ReadNotFoundError("content search needs SQLite FTS5, which this server lacks")

    def query(conn: sqlite3.Connection) -> dict[str, Any]:
        if not has_content_index(conn):
            return search_record([], False, PartialRuns(0, []))
        # Stopped in the database too, not only unanswered, at the deadline of the read.
        with time_limit(conn, stores.deadline):
            hits = search_content(
                conn,
                params.text,
                limit=params.limit + 1,  # one past the limit shows whether the list was cut
                since=params.since,
                until=params.until,
                status=params.status,
                stream=params.stream,
                create=False,
            )
            partial = partly_indexed_runs(
                conn, since=params.since, until=params.until, status=params.status, create=False
            )
        return search_record(hits[: params.limit], len(hits) > params.limit, partial)

    record = read_registry(stores.registry, (ensure_runs_cache,), query, deadline=stores.deadline)
    record["items"], cut = _cut(record["items"], most)
    record["truncated"] = record["truncated"] or cut
    return Answer(record, cut)


def _over_manifest_limits(directory: Path, names: tuple[str, ...]) -> bool:
    """True when one of *names* is over the manifest limits of this request.

    Each capsule is held to them on its own, as the lookup of a run by its id does.
    """
    from novafabric._capsule_fs import CapsuleEntryError  # noqa: PLC0415
    from novafabric._capsule_manifest import SEALED_ENVELOPE  # noqa: PLC0415
    from novafabric.diff._engine import (  # noqa: PLC0415
        ComparisonTooLargeError,
        ReadLimits,
        manifest_reader,
    )
    from novafabric.diff._shape import (  # noqa: PLC0415
        TooDeepError,
        TooManyValuesError,
        scan_json_line,
    )
    from novafabric.serve.capsule_access import manifest_limits  # noqa: PLC0415
    from novafabric.trust.novaseal.envelope import (  # noqa: PLC0415
        EnvelopeError,
        extract_payload,
    )

    limits = manifest_limits()
    if limits is None:
        return False
    values, depth, size = limits
    bounds = ReadLimits(max_values=values, max_depth=depth, max_manifest_bytes=size)
    for name in names:
        try:
            data = manifest_reader(bounds)(directory, name)
            if name == SEALED_ENVELOPE:  # the manifest is encoded inside it
                scan_json_line(extract_payload(data), values, depth)
        except (ComparisonTooLargeError, TooManyValuesError, TooDeepError):
            return True
        except (
            OSError,
            CapsuleEntryError,
            EnvelopeError,
            # JSON that is not an envelope: a list, or a payload that is not text.
            AttributeError,
            TypeError,
            ValueError,
            KeyError,
        ):
            continue  # not usable: the read that follows says so
    return False


def _member_dirs(
    stores: ReadStores, session_id: str, run_id: str, refused: set[str]
) -> list[Path]:
    """The directories of the server's stores that may hold a member of a session.

    A location that the session records is not one of them. *refused* gets each run id
    whose capsule is there and is not read.
    """
    from fastapi import HTTPException  # noqa: PLC0415

    from novafabric.serve.capsule_access import (  # noqa: PLC0415
        refuse_top_level_links,
        resolve_capsule,
    )

    if not is_safe_path_segment(run_id):
        refused.add(run_id)
        return []
    found: list[Path] = []
    if stores.capsules is not None:
        try:
            found.append(resolve_capsule(run_id, stores.capsules))
        except HTTPException as exc:
            if exc.status_code == 409:  # the run changed while it was read
                raise
            if exc.status_code == 403:
                refused.add(run_id)
    bundled = stores.sessions / session_id / "capsules"  # of an imported session
    own = bundled / run_id
    if not bundled.is_symlink() and not own.is_symlink() and own.is_dir():
        try:
            found.append(refuse_top_level_links(own))
        except HTTPException:
            refused.add(run_id)
    return found


def _is_recorded_at(location: str, directory: Path, session_dir: Path) -> bool:
    """True when the recorded *location* of a member names *directory*.

    Only the server's own directory and the session's are resolved: the recorded text is
    compared with them and is never opened.
    """
    real = os.path.realpath(directory)
    if os.path.isabs(location):
        return os.path.normpath(location) in (os.path.normpath(directory), real)
    return os.path.normpath(location) in (
        os.path.relpath(directory, session_dir),
        os.path.relpath(real, os.path.realpath(session_dir)),
    )


def _session_show(stores: ReadStores, params: SessionParams, most: int) -> Answer:
    from novafabric.session.manifest import (  # noqa: PLC0415
        SessionIntegrityError,
        SessionNotFoundError,
        SessionTooLargeError,
        load_session,
        parse_capsule_ref,
    )
    from novafabric.session.view import resolve_members, session_record  # noqa: PLC0415

    refused: set[str] = set()
    looked: dict[str, list[Path]] = {}

    def locate(member: Any) -> list[Path]:
        _check_time(stores)
        directories = _member_dirs(stores, params.session_id, member.run_id, refused)
        if any(_over_manifest_limits(found, ("capsule.yaml",)) for found in directories):
            raise ReadLimitError("a member's capsule.yaml is over the read limit")
        if any(_log_over_the_limit(found / "model-calls.jsonl") for found in directories):
            raise ReadTooLargeError("a member's model-calls.jsonl is over the read limit")
        looked[member.run_id] = directories
        return directories

    session_dir = stores.sessions / params.session_id

    def not_the_recorded_copy(found: Any) -> bool:
        location = parse_capsule_ref(found.member.capsule_ref)[0]
        return found.status == "tampered" and location is not None and not any(
            _is_recorded_at(location, directory, session_dir)
            for directory in looked[found.member.run_id]
        )

    try:
        manifest = load_session(
            params.session_id, stores.sessions, follow_links=False, max_bytes=_MAX_LOG_BYTES
        )
        # A capsule of the same id that does not match, when the recorded one was not looked
        # at, says nothing about the recorded one: that member is not read, not changed.
        resolved = [
            r.model_copy(update={"status": "missing", "capsule_dir": None})
            if not_the_recorded_copy(r) else r
            for r in resolve_members(manifest, stores.sessions, locate=locate)
        ]
        recorded = any(
            r.status == "missing" and parse_capsule_ref(r.member.capsule_ref)[0]
            for r in resolved
        )
    except SessionNotFoundError as exc:
        raise ReadNotFoundError("there is no session with this id") from exc
    except SessionTooLargeError as exc:
        raise ReadTooLargeError("session.json of this session is over the read limit") from exc
    except SessionIntegrityError as exc:
        raise ValueError("the session cannot be used") from exc

    record = session_record(manifest, resolved)
    # The run view opens runs of the capsule directory only. A copy read from the session's
    # own folder is said as that, or a reader would be sent to no run, or to another copy.
    bundled = session_dir / "capsules"
    for shown, member in zip(record["members"], resolved, strict=True):
        if member.capsule_dir is not None and Path(member.capsule_dir).parent == bundled:
            shown["from_session_folder"] = True
    record["members"], cut = _cut(record["members"], most)
    record["session"]["member_runs"], listed_cut = _cut(record["session"]["member_runs"], most)
    warnings = []
    if refused:
        warnings.append(
            f"{len(refused)} member capsule(s) are not read: a link, a special file, "
            "or a name that is no run id"
        )
    if recorded:
        warnings.append(
            "a recorded capsule location is not followed here; `nova session show` reads it"
        )
    return Answer(record, cut or listed_cut, tuple(warnings))


def _past_the_cap(most: int) -> str:
    return (
        f"no saved view has this id or name in the first {most} view files; "
        "ask for it by its file name"
    )


def _view_show(stores: ReadStores, params: ViewParams, most: int) -> Answer:
    from novafabric.views.errors import (  # noqa: PLC0415
        ViewNotFoundError,
        ViewParseError,
        ViewScanLimitError,
    )
    from novafabric.views.model import view_record  # noqa: PLC0415
    from novafabric.views.store import read_view_file, resolve_view_file  # noqa: PLC0415

    name = stored_view_ref(params.name, stores.views, most=most)
    try:
        path = resolve_view_file(
            name,
            stores.views,
            most=most,
            on_file=lambda: _check_time(stores),
        )
        view = read_view_file(path)
    except ViewScanLimitError as exc:
        raise ReadNotFoundError(_past_the_cap(most)) from exc
    except ViewNotFoundError as exc:
        raise ReadNotFoundError("no saved view has this id or name") from exc
    except ViewParseError as exc:
        raise ValueError("the saved view cannot be used") from exc
    return Answer(view_record(view, path))


def _trend(stores: ReadStores, params: TrendParams, most: int) -> Answer:
    from novafabric._capsule_manifest import (  # noqa: PLC0415
        MANIFEST_NAMES,
        SEALED_ENVELOPE,
        entry_exists,
    )
    from novafabric.eval.score_store import stored_score_files  # noqa: PLC0415
    from novafabric.eval.scores import SCORES_FILENAME  # noqa: PLC0415
    from novafabric.query.indexer import MODEL_CALLS_FILENAME  # noqa: PLC0415
    from novafabric.trend import TrendError, build_trend_report  # noqa: PLC0415
    from novafabric.views.errors import ViewNotFoundError, ViewScanLimitError  # noqa: PLC0415

    if stores.capsules is None or not stores.capsules.is_dir():
        raise ReadNotFoundError("this server has no capsule directory")
    def admit(capsule: Path) -> str | None:
        _check_time(stores)
        sealed = entry_exists(capsule, SEALED_ENVELOPE)
        if _over_manifest_limits(capsule, (SEALED_ENVELOPE,) if sealed else MANIFEST_NAMES):
            return "its manifest is over this server's read limit"
        for name in (MODEL_CALLS_FILENAME, SCORES_FILENAME):
            if _log_over_the_limit(capsule / name):
                return f"its {name} is over this server's read limit"
        home, stored = stored_score_files(capsule)
        if any(_log_over_the_limit(home / name) for name in stored):
            return "its stored scores are over this server's read limit"
        return None

    chosen = params.model_dump()
    if params.view is not None:
        chosen["view"] = stored_view_ref(params.view, stores.views, most=most)
    try:
        report = build_trend_report(
            stores.capsules,
            **chosen,
            views_dir=stores.views,
            name_errors=False,
            on_capsule=admit,
            view_files_most=most,
            on_view_file=lambda: _check_time(stores),
        )
    except TrendError as exc:
        if isinstance(exc.__cause__, ViewScanLimitError):
            raise ReadNotFoundError(_past_the_cap(most)) from exc
        if isinstance(exc.__cause__, ViewNotFoundError):
            raise ReadNotFoundError("no saved view has this id or name") from exc
        raise ValueError("the saved view cannot be used") from exc
    keys = [key for key in ("series", "warnings") if key in report]
    return _cut_lists(report, most, *keys)


def _mcp_card_show(stores: ReadStores, params: CardParams, most: int) -> Answer:
    from novafabric.mcp.servercard import (  # noqa: PLC0415
        live_server_card,
        server_card_record,
    )

    card = live_server_card(params.base_url, stores.server_config)
    return Answer(server_card_record(card))


# ---------------------------------------------------------------------------
# GUI evidence, media, provenance, memory and the AI-BOM of one run
# ---------------------------------------------------------------------------

#: The most observations or provenance entries that one read compares with their files.
_MAX_CHECKED_ITEMS: Final = MAX_LISTED_ROWS


def _reportable_run(
    stores: ReadStores, run_id: str, command: str, records: tuple[str, ...] = ()
) -> Path:
    """The run's directory, when *command* would report on it: manifest and seal readable."""
    from novafabric.cli._capsule_check import capsule_problem  # noqa: PLC0415

    directory = _run_directory(stores, run_id)
    if capsule_problem(directory, command, records=records) is not None:
        raise ValueError("this run cannot be reported on")
    return directory


def _member_text(directory: Path, name: str, command: str) -> str | None:
    """File *name* of the run, under the read limit and behind no link; ``None`` if absent."""
    from novafabric._capsule_fs import (  # noqa: PLC0415
        CapsuleEntryError,
        CapsuleFileTooLargeError,
        read_capsule_text,
    )

    try:
        return read_capsule_text(directory, name, operation=command, max_bytes=_MAX_LOG_BYTES)
    except FileNotFoundError:
        return None
    except CapsuleFileTooLargeError as exc:
        raise ReadTooLargeError(f"{name} of this run is over the read limit") from exc
    except CapsuleEntryError as exc:
        raise ValueError(f"{name} cannot be used") from exc


def _capture_ui_show(stores: ReadStores, params: RunParams, most: int) -> Answer:
    from novafabric.cli.capture_ui import ui_show_record  # noqa: PLC0415

    record = ui_show_record(_run_manifest(stores, params.run_id).data)
    truncated = False
    for facet, key in (("ui_actions", "actions"), ("ui_observations", "observations")):
        if record[facet] is not None:
            record[facet][key], cut = _cut(record[facet][key], most)
            truncated = truncated or cut
    return Answer(record, truncated)


def _capture_ui_verify(stores: ReadStores, params: RunParams, most: int) -> Answer:
    from novafabric.capture.ui import UiFacetError, observations_from_capsule  # noqa: PLC0415
    from novafabric.cli.capture_ui import ui_verify_record  # noqa: PLC0415

    manifest = _run_manifest(stores, params.run_id)
    try:  # as the command: nothing was verified, which is not "nothing to verify"
        facet = observations_from_capsule(manifest.data)
    except UiFacetError as exc:
        raise ValueError("capsule.yaml cannot be used") from exc
    if facet is not None:
        stored = sum(1 for observation in facet.observations if observation.blob_ref)
        if stored > _MAX_CHECKED_ITEMS:
            raise ReadTooLargeError("this run stores more observations than are checked here")
        _hold_run_size(stores, manifest.capsule_dir)
    record = ui_verify_record(facet, manifest.capsule_dir, check=partial(_check_time, stores))
    if facet is None:
        return Answer(record)
    return _cut_lists(record, most, "unresolved")


def _media_list(stores: ReadStores, params: RunParams, most: int) -> Answer:
    from novafabric._capsule_fs import CapsuleEntryError  # noqa: PLC0415
    from novafabric._skipped_lines import (  # noqa: PLC0415
        count_skipped_lines,
        skipped_lines_notes,
    )
    from novafabric.capture.media import iter_media_parts  # noqa: PLC0415
    from novafabric.cli.media import media_list_record  # noqa: PLC0415

    directory = _reportable_run(stores, params.run_id, "nova media list")
    warnings = _seal_warnings(stores, directory)
    _hold_log(directory / "model-calls.jsonl")
    try:
        rows = list(iter_media_parts(directory))
        skipped = count_skipped_lines(directory, "model-calls.jsonl")
    except CapsuleEntryError as exc:
        raise ValueError("model-calls.jsonl cannot be used") from exc
    records, cut = _cut(media_list_record(rows), most)
    notes = tuple(skipped_lines_notes(skipped, "the media list"))
    return Answer(records, cut, warnings + notes)


def _media_for_reader(stores: ReadStores, record: Any) -> Any:
    """A media part is listed as the log has it: a key added to it is somebody's.

    So its keys are treated as those of a ``metadata`` map: one that names a secret
    shows no value.
    """
    return [_for_reader(stores, {"metadata": part})["metadata"] for part in record]


def _recorded_facet(stores: ReadStores, run_id: str) -> tuple[Manifest, tuple[str, ...]]:
    """``capsule.yaml`` and the seal warnings of a run, as ``nova provenance`` reads it."""
    from novafabric.cli._capsule_check import unusable_seal_problem  # noqa: PLC0415

    directory = _run_directory(stores, run_id)
    if unusable_seal_problem(directory) is not None:  # the command exits here too
        raise ValueError("the seal of this run cannot be read")
    warnings = _seal_warnings(stores, directory)
    return _run_manifest(stores, run_id), warnings


def _provenance_show(stores: ReadStores, params: RunParams, most: int) -> Answer:
    from novafabric.cli.provenance import provenance_show_record  # noqa: PLC0415
    from novafabric.trust.provenance.c2pa_bind import facet_from_capsule  # noqa: PLC0415

    manifest, warnings = _recorded_facet(stores, params.run_id)
    record = provenance_show_record(facet_from_capsule(manifest.data))
    lists = [key for key in ("entries",) if key in record]
    return replace(_cut_lists(record, most, *lists), warnings=warnings)


def _hold_sidecars(directory: Path) -> None:
    """Refuse provenance manifests that together are over what is read of them."""
    from novafabric.trust.provenance.c2pa_bind import SIDECAR_SUFFIX  # noqa: PLC0415

    total = 0
    try:
        with os.scandir(directory / "outputs") as entries:
            for entry in entries:
                if entry.name.endswith(SIDECAR_SUFFIX):
                    total += entry.stat(follow_symlinks=False).st_size
    except (FileNotFoundError, NotADirectoryError):
        return
    if total > _MAX_LOG_BYTES:
        raise ReadTooLargeError("the provenance manifests of this run are over the read limit")


def _provenance_verify(stores: ReadStores, params: RunParams, most: int) -> Answer:
    from novafabric._capsule_fs import CapsuleEntryError  # noqa: PLC0415
    from novafabric.cli.provenance import provenance_verify_record  # noqa: PLC0415
    from novafabric.trust.provenance.c2pa_bind import (  # noqa: PLC0415
        facet_from_capsule,
        recheck_facet,
    )

    manifest, warnings = _recorded_facet(stores, params.run_id)
    facet = facet_from_capsule(manifest.data)
    if facet is None:
        return Answer(provenance_verify_record(None), False, warnings)
    if len(facet.entries) > _MAX_CHECKED_ITEMS:
        raise ReadTooLargeError("this run records more manifests than are checked here")
    directory = manifest.capsule_dir
    _hold_run_size(stores, directory)  # a binding is checked against the stored bytes
    _hold_log(directory / "model-calls.jsonl")
    _hold_sidecars(directory)
    try:
        facet, not_rechecked = recheck_facet(directory, facet, check=partial(_check_time, stores))
    except CapsuleEntryError as exc:
        raise ValueError("model-calls.jsonl cannot be used") from exc
    record = provenance_verify_record(facet, not_rechecked)
    return replace(_cut_lists(record, most, "verified"), warnings=warnings)


def _provenance_watermark_show(stores: ReadStores, params: RunParams, most: int) -> Answer:
    from novafabric.cli.provenance import watermark_show_record  # noqa: PLC0415
    from novafabric.trust.provenance.watermark import facet_from_capsule  # noqa: PLC0415

    manifest, warnings = _recorded_facet(stores, params.run_id)
    record = watermark_show_record(facet_from_capsule(manifest.data))
    lists = [key for key in ("entries",) if key in record]
    return replace(_cut_lists(record, most, *lists), warnings=warnings)


def _memory_trace(stores: ReadStores, params: MemoryTraceParams, most: int) -> Answer:
    from novafabric.cli.memory import (  # noqa: PLC0415
        MEMORY_EVENTS_FILE,
        events_of_text,
        memory_trace_record,
    )

    searched = []
    seals: set[str] = set()
    skipped = size = 0
    for run_id in (params.run_id, *params.also):
        _check_time(stores)
        directory = _reportable_run(stores, run_id, "nova memory trace", (MEMORY_EVENTS_FILE,))
        seals.update(_seal_warnings(stores, directory))
        try:  # together, before any is read: they are held in memory together
            size += os.lstat(directory / MEMORY_EVENTS_FILE).st_size
        except FileNotFoundError:
            pass
        if size > _MAX_LOG_BYTES:
            raise ReadTooLargeError("the memory operations of these runs are over the read limit")
        text = _member_text(directory, MEMORY_EVENTS_FILE, "nova memory trace")
        events, unread = events_of_text(text or "")
        searched.append(events)
        skipped += unread
    warnings = sorted(seals)
    if skipped:
        warnings.append(f"{skipped} unreadable line(s) of {MEMORY_EVENTS_FILE} are not searched")
    answer = _cut_lists(memory_trace_record(params.key, searched), most, "writers", "readers")
    return replace(answer, warnings=tuple(warnings))


def _aibom_validate(stores: ReadStores, params: RunParams, most: int) -> Answer:
    from novafabric._json_depth import loads_bounded  # noqa: PLC0415
    from novafabric.cli.aibom import aibom_validate_record  # noqa: PLC0415

    directory = _run_directory(stores, params.run_id)
    text = _member_text(directory, "aibom.json", "nova aibom validate")
    if text is None:
        raise ReadNotFoundError("this run has no aibom.json")
    payload = loads_bounded(text)  # its errors are the router's fixed 422
    if not isinstance(payload, dict):
        raise ValueError("aibom.json is not a JSON object")
    record = aibom_validate_record(payload, check=partial(_check_time, stores))
    return _cut_lists(record, most, "errors")


def _run_read(command: str, run: Callable[[ReadStores, Any, int], Answer], **more: Any) -> Any:
    """A read of one run: *command* with a run id for its capsule."""
    name = command.removeprefix("nova ")
    fields: dict[str, Any] = {
        "params": RunParams,
        "scope": Scope.read,
        "stores": ("capsule_dir",),
        "for_reader": _for_reader,
        **more,
    }
    return ReadOperation(
        id=name.replace(" ", "."),
        slug=name.replace(" ", "-"),
        command=command,
        run=run,
        **fields,
    )


#: The stores of a run read that also checks the run's seal, against the NovaSeal log.
_SEALED_RUN_STORES: Final = ("capsule_dir", "seal_log")


_RUN_RECORD_OPERATIONS: Final = (
    _run_read("nova capture-ui show", _capture_ui_show),
    _run_read("nova capture-ui verify", _capture_ui_verify),
    _run_read(
        "nova media list", _media_list, for_reader=_media_for_reader, stores=_SEALED_RUN_STORES
    ),
    _run_read("nova provenance show", _provenance_show, stores=_SEALED_RUN_STORES),
    _run_read("nova provenance verify", _provenance_verify, stores=_SEALED_RUN_STORES),
    _run_read(
        "nova provenance watermark show", _provenance_watermark_show, stores=_SEALED_RUN_STORES
    ),
    _run_read(
        "nova memory trace", _memory_trace, params=MemoryTraceParams, stores=_SEALED_RUN_STORES
    ),
    _run_read("nova aibom validate", _aibom_validate, alone=True),
)


_MORE_OPERATIONS: Final = (
    ReadOperation(
        id="search",
        slug="search",
        command="nova search",
        params=SearchParams,
        scope=Scope.read,
        stores=("content_index", "runs_cache"),
        run=_search,
    ),
    ReadOperation(
        id="session.show",
        slug="session-show",
        command="nova session show",
        params=SessionParams,
        scope=Scope.read,
        stores=("sessions", "capsule_dir"),
        path_fields=frozenset({"capsule_dir"}),
        name_fields=frozenset({"capsule_ref"}),
        for_reader=partial(_for_reader, at=_SESSION_PLACES),
        run=_session_show,
    ),
    ReadOperation(
        id="view.show",
        slug="view-show",
        command="nova view show",
        params=ViewParams,
        scope=Scope.read,
        stores=("saved_views",),
        path_fields=frozenset({"path"}),
        for_reader=_view_for_reader,
        run=_view_show,
    ),
    ReadOperation(
        id="trend",
        slug="trend",
        command="nova trend",
        params=TrendParams,
        scope=Scope.read,
        stores=("capsule_dir", "saved_views", "score_store"),
        for_reader=_trend_for_reader,
        run=_trend,
    ),
    ReadOperation(
        id="mcp.card.show",
        slug="mcp-card-show",
        command="nova mcp card show",
        params=CardParams,
        scope=Scope.read,
        stores=("server_config",),
        run=_mcp_card_show,
    ),
)


# ---------------------------------------------------------------------------
# The verdicts of ``energy verify`` and ``ledger verify``, and the knowledge graph
# ---------------------------------------------------------------------------

#: The records, and the chain entries, of the streams one ledger check reads.
_MAX_LEDGER_RECORDS: Final = 200_000
#: The commas of one chain file: a real entry has four.
_MAX_CHAIN_COMMAS: Final = 5 * _MAX_LEDGER_RECORDS
#: ``attestations.jsonl`` when a root key makes every line of it a signature check.
_MAX_ATTESTATION_BYTES: Final = 1024 * 1024
_MAX_ATTESTATION_LINES: Final = 500

_PublicKeyPem = Annotated[
    str, Field(min_length=1, max_length=4096), AfterValidator(_public_key_pem)
]


class LedgerVerifyParams(RunParams):
    public_key: _PublicKeyPem | None = Field(
        default=None,
        description="One PEM Ed25519 public key; without a key no signature is checked",
    )
    root_public_key: _PublicKeyPem | None = Field(
        default=None,
        description="The first public key of a ledger whose key may have been rotated",
    )
    observed_epoch: Annotated[int, Field(ge=0)] | None = Field(
        default=None, description="Reject a checkpoint epoch below this"
    )


class KgAgentParams(_Params):
    agent_id: _Text


def _hold_manifests(directory: Path) -> None:
    """Refuse a run whose manifest is over the read limit, before a check parses it."""
    from novafabric._capsule_manifest import MANIFEST_NAMES, SEALED_ENVELOPE  # noqa: PLC0415

    sealed = os.path.lexists(directory / SEALED_ENVELOPE)
    if _over_manifest_limits(directory, (SEALED_ENVELOPE,) if sealed else MANIFEST_NAMES):
        raise ReadLimitError("capsule.yaml is over the read limit")


#: A receipt's hash is its own: without a seal over the file, whoever edits one rehashes it.
_UNSEALED_RECEIPTS: Final = (
    "no sealed digest covers these receipts: only each receipt's own hash and consistency "
    "were checked, no seal or signature"
)


#: What a reader gets for a recorded text of a verdict that there was no time to clean.
_NOT_CLEANED: Final = "[withheld: not cleaned in time]"
#: Where a verdict holds recorded text. Its other fields are words of the server's own.
_VERDICT_TEXTS: Final[tuple[Position, ...]] = (
    ("failures", "*", "receipt_id"),
    ("failures", "*", "errors", "*"),
    ("streams", "*", "stream"),
    ("unanchored_streams", "*"),
    ("reasons", "*"),
)


def _verdict_for_reader(stores: ReadStores, record: Any) -> Any:
    """*record*, a verdict, as a role below ``admin`` gets it, within the deadline.

    Its recorded texts are cleaned for half of the time that is left and withheld after
    that: however long or hostile they are, the reader still gets the verdict.
    """
    if stores.deadline is None:
        return _for_reader(stores, record)
    until = (time.monotonic() + stores.deadline) / 2

    def in_time(value: str) -> str:
        return _NOT_CLEANED if time.monotonic() > until else clean_text(value)

    return _for_reader(stores, record, at=dict.fromkeys(_VERDICT_TEXTS, in_time))


def _shown_bytes(row: Any) -> int:
    """A row as large as it is shown: its texts are cut only after they are cleaned."""
    return _row_bytes(shown_verdict(row)[0])


def _energy_verify(stores: ReadStores, params: RunParams, most: int) -> Answer:
    from novafabric._capsule_fs import CapsuleEntryError  # noqa: PLC0415
    from novafabric.capsule._manifest_write import is_sealed  # noqa: PLC0415
    from novafabric.compliance.export._seal_guard import seal_verdict  # noqa: PLC0415
    from novafabric.energy._verify import (  # noqa: PLC0415
        unreadable_receipts,
        verify_receipts,
    )

    # The manifest is read first, as by the other reads of a run: one that cannot be
    # used, or a directory swapped since it was resolved, is refused here.
    _hold_manifests(_run_manifest(stores, params.run_id).capsule_dir)
    directory = _reportable_run(
        stores, params.run_id, "nova energy verify", ("energy-receipts.jsonl",)
    )
    _hold_log(directory / "energy-receipts.jsonl")
    if is_sealed(directory):
        _hold_run_size(stores, directory)  # to verify a seal is to read every sealed file
    _check_time(stores)
    seal = seal_verdict(directory, ("energy-receipts.jsonl",)).coverage
    try:
        found = verify_receipts(
            directory, seal_sound=seal != "invalid", check=partial(_check_time, stores)
        )
    except (ValueError, CapsuleEntryError) as exc:  # as the command: an integrity failure
        found = unreadable_receipts(getattr(exc, "line", None))
    answer = _cut_lists(
        found.model_dump(mode="json"), most, "failures", weigh=_shown_bytes
    )
    if found.verdict == "no_receipts":
        return replace(answer, warnings=("this run has no energy receipt: nothing was checked",))
    if found.verdict != "failed" and seal != "bound":
        return replace(answer, warnings=(_UNSEALED_RECEIPTS,))
    return answer


def _occurrences(
    directory: Path, path: Path, marks: tuple[bytes, ...], stores: ReadStores
) -> int:
    """How often *marks* occur in *path*, a file of the capsule *directory*."""
    from novafabric._capsule_fs import open_capsule_file  # noqa: PLC0415

    rel = path.relative_to(directory).as_posix()
    total = 0
    with open_capsule_file(directory, rel, operation="ledger verify") as handle:
        while block := handle.read(1024 * 1024):
            _check_time(stores)
            total += sum(block.count(mark) for mark in marks)
    return total


class _LedgerBudget:
    """What one ledger check has been asked to read, held before each stream is read."""

    def __init__(self, stores: ReadStores, directory: Path) -> None:
        self.stores, self.directory = stores, directory
        self.heads = self.size = self.records = 0

    def take(self, stream: str) -> None:
        from novafabric._capsule_fs import CapsuleEntryError  # noqa: PLC0415
        from novafabric.trust.ledger._chain import (  # noqa: PLC0415
            chain_path_for,
            jsonl_path_for,
        )

        _check_time(self.stores)
        self.heads += 1  # a stream the checkpoint names twice is read twice
        if self.heads > _MAX_CHECKED_ITEMS:
            raise StreamsLimitError
        entries = 0
        for path, marks in (
            (jsonl_path_for(self.directory, stream), (b"\n", b"\r")),
            (chain_path_for(self.directory, stream), (b"{",)),
        ):
            try:
                found = path.lstat()
            except OSError:
                continue  # the verifier says what is missing or cannot be read
            if not stat.S_ISREG(found.st_mode):
                continue  # the verifier refuses it, and reads nothing
            self.size += found.st_size
            if self.size > _MAX_LEDGER_BYTES:
                raise StreamsLimitError
            try:
                entries = max(entries, _occurrences(self.directory, path, marks, self.stores))
                if marks == (b"{",) and (
                    _occurrences(self.directory, path, (b",",), self.stores) > _MAX_CHAIN_COMMAS
                ):
                    raise StreamsLimitError
            except (PermissionError, CapsuleEntryError):
                continue  # the verifier says that it cannot be read
        self.records += entries
        if self.records > _MAX_LEDGER_RECORDS:
            raise StreamsLimitError


def _hold_attestations(stores: ReadStores, directory: Path) -> None:
    """Bound ``attestations.jsonl``, of which a root key makes every line be verified."""
    from novafabric._capsule_fs import CapsuleEntryError  # noqa: PLC0415
    from novafabric.capsule._manifest_write import is_sealed  # noqa: PLC0415
    from novafabric.trust.ledger._anchor import ATTESTATION_STREAM  # noqa: PLC0415

    path = directory / ATTESTATION_STREAM
    try:
        found = path.lstat()
    except FileNotFoundError:
        return
    if not stat.S_ISREG(found.st_mode):
        return  # the verifier refuses it
    if found.st_size > _MAX_ATTESTATION_BYTES:
        raise StreamsLimitError
    try:
        lines = _occurrences(directory, path, (b"\n", b"\r"), stores)
    except (PermissionError, CapsuleEntryError):
        return  # the verifier says that it cannot be read
    if lines > _MAX_ATTESTATION_LINES:
        raise StreamsLimitError
    if is_sealed(directory):
        _hold_run_size(stores, directory)  # a rotation line is held to the sealed files


def _ledger_verify(stores: ReadStores, params: LedgerVerifyParams, most: int) -> Answer:
    from novafabric._capsule_fs import CapsuleEntryError  # noqa: PLC0415
    from novafabric.evidence.signing import verify_with_pem  # noqa: PLC0415
    from novafabric.trust.ledger._report import verification_record  # noqa: PLC0415
    from novafabric.trust.ledger._verify import verify_ledger  # noqa: PLC0415

    directory = _run_manifest(stores, params.run_id).capsule_dir
    checkpoint = directory / ".ledger" / "checkpoint.json"
    try:
        if checkpoint.lstat().st_size > _MAX_STORED_RECORD_BYTES:
            raise ReadTooLargeError("the ledger checkpoint of this run is over the read limit")
    except OSError:
        pass  # the verdict says whether there is none, or one that cannot be read

    def pem(value: str | None) -> bytes | None:
        return None if value is None else value.strip().encode("ascii") + b"\n"

    key, root = pem(params.public_key), pem(params.root_public_key)
    verify_fn = None
    if root is not None:
        _hold_attestations(stores, directory)
    elif key is not None:
        given = key

        def verify_fn(pae: bytes, signature: bytes) -> bool:
            return verify_with_pem(given, pae, signature)

    pinned = key if root is not None else None
    try:
        verdict = verify_ledger(
            directory,
            None,
            verify_fn,
            observed_epoch=params.observed_epoch,
            root_public_pem=root,
            pinned_public_pem=pinned,
            before_stream=_LedgerBudget(stores, directory).take,
            check=partial(_check_time, stores),
        )
    except CapsuleEntryError as exc:  # a link or special file on the way
        raise ValueError("a ledger file cannot be used") from exc
    record = verification_record(verdict, pinned=pinned is not None).model_dump(mode="json")
    lists = ("streams", "unanchored_streams", "reasons")
    answer = _cut_lists(record, most, *lists, weigh=_shown_bytes)
    warnings = []
    if verdict.ok and not verdict.signature_checked:
        warnings.append("no public key was given: the checkpoint's signature was not verified")
    if verdict.unanchored_streams:
        warnings.append(
            f"{len(verdict.unanchored_streams)} .jsonl file(s) are not covered by the "
            "checkpoint and were not verified"
        )
    return replace(answer, warnings=tuple(warnings))


def _kg_built(stores: ReadStores) -> bool:
    if stores.kg is None or stores.kg_worker is None:
        raise ReadNotFoundError("this server has no knowledge graph")
    try:
        os.stat(stores.kg)
    except OSError as exc:
        # A link to nowhere, a file where a directory has to be, a place that may not be
        # read: "no graph was built" would hide each of them.
        nearest = next(p for p in (stores.kg, *stores.kg.parents) if os.path.lexists(p))
        if isinstance(exc, FileNotFoundError) and nearest != stores.kg and os.path.isdir(nearest):
            return False
        raise ReadUnusableError("the knowledge graph cannot be read") from exc
    return True


def _kg_call(stores: ReadStores, op: str, args: dict[str, Any]) -> Any:
    """*op* in a worker process of the server's gateway, which never writes the store."""
    from novafabric.kg.isolated import (  # noqa: PLC0415
        KGBusyError,
        KGOpError,
        KGUnavailableError,
    )

    assert stores.kg is not None and stores.kg_worker is not None  # _kg_built
    wait = None if stores.deadline is None else stores.deadline - time.monotonic()
    try:
        return stores.kg_worker().call(stores.kg, op, args, wait_timeout=wait)
    except KGBusyError as exc:
        raise ReadUnavailableError("the knowledge graph is busy; try again") from exc
    except KGUnavailableError as exc:
        raise ReadUnavailableError(
            "the knowledge graph is off on this server; its log says why"
        ) from exc
    except ImportError as exc:
        raise ReadUnavailableError("the knowledge graph needs the scale-kg extra") from exc
    except KGOpError as exc:  # its text quotes the exception: the log keeps it
        raise ReadUnusableError("the knowledge graph cannot be read") from exc


_NO_GRAPH: Final = "no knowledge graph has been built on this server: nothing was checked"


def _kg_query(stores: ReadStores, params: KgAgentParams, most: int) -> Answer:
    if not _kg_built(stores):
        empty = {"agent_id": params.agent_id, "models": [], "tools": [], "mcp_servers": []}
        return Answer(empty, warnings=(_NO_GRAPH,))
    record = _kg_call(stores, "agent_report", {"agent_id": params.agent_id, "most": most})
    more = record.pop("truncated", False)
    answer = _cut_lists(record, most, "models", "tools", "mcp_servers")
    return replace(answer, truncated=answer.truncated or more)


def _kg_audit(stores: ReadStores, params: NoParams, most: int) -> Answer:
    if not _kg_built(stores):
        return Answer({"store_health": "absent", "issues": []}, warnings=(_NO_GRAPH,))
    record = _kg_call(stores, "audit_report", {})
    if record.get("store_health") != "ok":  # its error text names the store
        raise ReadUnusableError("the knowledge graph cannot be audited")
    del record["db_path"]
    answer = _cut_lists(record, most, "issues")
    if any(value for name, value in record.items() if name.startswith("node_")):
        return answer
    return replace(answer, warnings=("the graph holds no node: there was nothing to check",))


_VERDICT_OPERATIONS: Final = (
    _run_read(
        "nova energy verify",
        _energy_verify,
        for_reader=_verdict_for_reader,
        shorten=shown_verdict,
        stores=_SEALED_RUN_STORES,
    ),
    _run_read(
        "nova ledger verify",
        _ledger_verify,
        params=LedgerVerifyParams,
        for_reader=_verdict_for_reader,
        shorten=shown_verdict,
    ),
    ReadOperation(
        id="kg.query",
        slug="kg-query",
        command="nova kg query",
        params=KgAgentParams,
        scope=Scope.read,
        stores=("knowledge_graph",),
        for_reader=_for_reader,
        run=_kg_query,
    ),
    ReadOperation(
        id="kg.audit",
        slug="kg-audit",
        command="nova kg audit",
        params=NoParams,
        # As ``GET /v1/kg/audit`` of the same command.
        scope=Scope.audit,
        stores=("knowledge_graph",),
        run=_kg_audit,
    ),
)


# ---------------------------------------------------------------------------
# Retention: status, plan and explain
# ---------------------------------------------------------------------------

_HOLDS_INCOMPLETE: Final = (
    "a legal-hold ledger could not be read completely; it counts as an active hold"
)


@contextmanager
def _retention_errors() -> Iterator[None]:
    from novafabric.retention import reads  # noqa: PLC0415

    try:
        yield
    except reads.CapsuleNotFoundError as exc:
        raise ReadNotFoundError("no capsule of this server has this id") from exc
    except reads.RetentionReadError as exc:
        raise ReadUnusableError(str(exc)) from exc
    except reads.RetentionTooLargeError as exc:
        raise ReadTooLargeError(str(exc)) from exc


def _retention_store(stores: ReadStores) -> tuple[Path, HoldLocations]:
    from novafabric.retention.holds import HoldLocations  # noqa: PLC0415

    if stores.capsules is None:
        raise ReadNotFoundError("this server has no capsule directory")
    return stores.capsules, stores.holds or HoldLocations(stores.capsules)


def _capsule_over_limits(directory: Path) -> bool:
    from novafabric.retention.sweep import (  # noqa: PLC0415
        MANIFEST_JSON,
        MANIFEST_YAML,
        SEALED_MANIFEST,
    )

    return _over_manifest_limits(directory, (MANIFEST_YAML, MANIFEST_JSON, SEALED_MANIFEST))


def _holds_warnings(hold_ids: Iterable[str]) -> list[str]:
    from novafabric.retention.holds import CORRUPT_HOLD_PREFIX  # noqa: PLC0415

    unread = any(hold.startswith(CORRUPT_HOLD_PREFIX) for hold in hold_ids)
    return [_HOLDS_INCOMPLETE] if unread else []


@dataclass(frozen=True)
class _Preview:
    """A sweep as ``nova retention plan`` previews it, and what is warned about it."""

    sweep: Any
    records: list[Any]
    excluded: list[Any]
    unknown: dict[str, list[str] | int]
    warnings: list[str]


def _retention_preview(stores: ReadStores, registry: str, action: str | None) -> _Preview:
    from novafabric.retention import reads  # noqa: PLC0415
    from novafabric.retention.actions import SweepExecutor  # noqa: PLC0415
    from novafabric.retention.models import RetentionAction  # noqa: PLC0415

    check = partial(_check_time, stores)
    capsules, locations = _retention_store(stores)
    sweep = reads.read_sweep(
        registry,
        capsules,
        locations,
        action=action,
        check=check,
        over_limits=_capsule_over_limits,
        now=datetime.now(timezone.utc),
    )

    class Timed(SweepExecutor):
        """The executor of the preview, which the deadline can stop between items."""

        def _dispatch(self, decision: Any, *, dry_run: bool) -> Any:
            check()
            return super()._dispatch(decision, dry_run=dry_run)

        def _subject_marks(self, item: Any) -> set[str]:
            check()  # a shred is compared with every other capsule of its subject
            return super()._subject_marks(item)

        def _opened_by(self, item: Any) -> set[str] | None:
            check()  # it may read the files of the capsule
            return super()._opened_by(item)

    pepper = os.environ.get("NOVA_PII_PEPPER", "")
    unreadable = [u.name for u in sweep.unreadable]  # names: apply's reason has the paths

    untold: list[bool] = []  # a preview could not read the keys

    def preview(plan: list[Any]) -> list[Any]:
        executor = Timed(
            registry=registry,
            principal="dry-run",
            audit_log=None,
            hold_roots=locations,
            pepper=pepper.encode("utf-8") if pepper else None,
            read_keys=None if stores.keys is None else partial(_subject_keys, stores),
            probe_check=check,  # one capsule can take longer than the request has
        )
        records = executor.execute(plan, dry_run=True, inventory=sweep.items, unreadable=unreadable)
        untold.append(executor.keys_unreadable)
        return [
            r if r.reason is None else r.model_copy(update={"reason": reads.shown_reason(r.reason)})
            for r in records
        ]

    records = preview(sweep.acted)
    shown = {d.item.item_id for d in sweep.excluded}
    excluded = [r for r in preview(sweep.plan) if r.item_id in shown] if shown else []

    warnings = _holds_warnings(sweep.hold_ids)
    keys, key_warnings = _unreadable_keys(stores, sweep.acted)
    warnings += key_warnings
    if any(untold):
        warnings.append(
            "the keys of the key store cannot be read without writing it, so this preview "
            "cannot tell whether a capsule that stays holds text of a subject; such a "
            "crypto-shred is shown skipped (inventory_incomplete)"
        )
    shreds = [b for b in sweep.bindings if b.action is RetentionAction.CRYPTO_SHRED]
    if any(d.action is RetentionAction.CRYPTO_SHRED for d in sweep.acted):
        warnings.append(
            "a crypto-shred checks only the capsules directly in this server's capsule "
            "directory; the key is shared with every other store of the home"
        )
    if unreadable:
        warnings.append(
            "some capsules could not be read; no binding is judged for them, so more may be "
            "due than is shown"
        )
    if shreds and unreadable:
        warnings.append(
            "some capsules could not be read; no crypto-shred destroys a key until they are "
            "repaired or removed"
        )
    unknown = reads.unknown_subjects(sweep.unreadable, sweep.items, keys)
    return _Preview(sweep, records, excluded, unknown, warnings)


def _subject_keys(stores: ReadStores) -> list[Any] | None:
    """The keys of the key store, without writing it; ``None`` when it cannot be read.

    They decide which capsule a shred would keep a key for. None leaves this request.
    """
    from novafabric._stored_record import StoredRecordError  # noqa: PLC0415
    from novafabric.pii.dek.store import read_keys_without_writing  # noqa: PLC0415

    assert stores.keys is not None
    try:
        return read_keys_without_writing(stores.keys, deadline=stores.deadline)
    except FileNotFoundError:
        return []
    except TimeoutError:
        raise  # the request's deadline: an answer without the keys would be another one
    except (StoredRecordError, OSError, sqlite3.Error):
        return None


def _unreadable_keys(stores: ReadStores, plan: list[Any]) -> tuple[int, list[str]]:
    """The damaged rows of the key store, counted only when a subject's key is due."""
    from novafabric._stored_record import StoredRecordError  # noqa: PLC0415
    from novafabric.pii.dek.store import (  # noqa: PLC0415
        count_unreadable_rows_without_writing,
    )
    from novafabric.retention.models import Decision, RetentionAction  # noqa: PLC0415

    due = any(
        d.decision is Decision.DUE
        and d.action is RetentionAction.CRYPTO_SHRED
        and (d.item.pii_subject_id is not None or d.item.pii_subject_refs)
        for d in plan
    )
    if not due or stores.keys is None:
        return 0, []
    try:
        anybodys, own = count_unreadable_rows_without_writing(
            stores.keys, deadline=stores.deadline
        )
    except TimeoutError:
        raise
    except (StoredRecordError, OSError, sqlite3.Error):
        return 0, [
            "the key store could not be read, so damaged keys are not counted; while that is "
            "so, apply destroys no key"
        ]
    if not anybodys + own:
        return 0, []
    return anybodys + own, [
        "some keys of the key store cannot be read; apply records a crypto-shred that needs "
        "one as error"
    ]


def _cut_unknown(unknown: dict[str, list[str] | int], most: int) -> bool:
    truncated = False
    for key, value in unknown.items():
        if isinstance(value, list):
            unknown[key], cut = _cut(value, most)
            truncated = truncated or cut
    return truncated


def _retention_status(stores: ReadStores, params: RetentionParams, most: int) -> Answer:
    from novafabric.retention import reads  # noqa: PLC0415
    from novafabric.retention.models import Decision, SweepOutcome  # noqa: PLC0415

    with _retention_errors():
        found = _retention_preview(stores, params.registry, None)
    sweep = found.sweep
    refused = {
        d.item.item_id
        for d, r in zip(sweep.acted, found.records, strict=True)
        if d.decision is Decision.DUE
        and r.outcome in (SweepOutcome.SKIPPED, SweepOutcome.DEFERRED)
    }
    rows = reads.status_rows(
        sweep.bindings, sweep.acted, sweep.excluded, sweep.items, sweep.options, refused,
        datetime.now(timezone.utc), partial(_check_time, stores),
    )  # fmt: skip
    record = reads.status_record(
        params.registry, sweep.options, sweep.capture_capsules, rows, found.unknown
    )
    answer = _cut_lists(record, most, "bindings")
    truncated = _cut_unknown(record["unknown_subjects"], most) or answer.truncated
    return Answer(record, truncated, tuple(found.warnings))


def _retention_plan(stores: ReadStores, params: RetentionPlanParams, most: int) -> Answer:
    from novafabric.retention import reads  # noqa: PLC0415
    from novafabric.retention.holds import RETENTION_POLICY_FILENAME  # noqa: PLC0415
    from novafabric.retention.sweep import capture_exclusion_notice  # noqa: PLC0415

    with _retention_errors():
        found = _retention_preview(stores, params.registry, params.action)
    sweep = found.sweep
    notice = None
    if not sweep.options.include_capture_capsules:
        notice = capture_exclusion_notice(  # the file by its name: not where it is
            sweep.capture_capsules, len(sweep.excluded), Path(RETENTION_POLICY_FILENAME)
        )
    record = reads.plan_record(
        params.registry, "dry-run", found.records, found.excluded, sweep.options,
        sweep.capture_capsules, notice, found.unknown,
    )  # fmt: skip
    answer = _cut_lists(record, most, "due", "held")
    capture = _cut_lists(record["capture_capsules"], most, "excluded")
    truncated = _cut_unknown(record["unknown_subjects"], most)
    truncated = truncated or answer.truncated or capture.truncated
    return Answer(record, truncated, tuple(found.warnings))


#: The registries whose policy one explain reads for binding holds.
MAX_POLICY_REGISTRIES: Final = 500


def _declared_binding_holds(stores: ReadStores, locations: HoldLocations) -> Any:
    """``declared_binding_holds``, a registry at a time, so the deadline stops it."""
    from novafabric.retention import binding_holds  # noqa: PLC0415
    from novafabric.server import capsule_delete  # noqa: PLC0415

    names: dict[str, None] = {}
    for name, _, _ in capsule_delete.policy_entries(locations):
        _check_time(stores)
        names[name] = None
        if len(names) > MAX_POLICY_REGISTRIES:
            raise ReadTooLargeError(
                f"more than {MAX_POLICY_REGISTRIES} registries have a retention policy, which "
                "is over the read limit"
            )
    holds: list[Any] = []
    unknown: dict[Any, None] = {}  # what may hide any registry is reported by every read
    for name in names:
        _check_time(stores)
        declared = binding_holds.declared_binding_holds(registry=name, extra_roots=locations)
        holds.extend(declared.holds)
        unknown.update(dict.fromkeys(declared.unknown))
    return binding_holds.DeclaredBindingHolds(tuple(holds), tuple(unknown))


def _retention_explain(stores: ReadStores, params: RetentionExplainParams, most: int) -> Answer:
    from novafabric.retention import reads  # noqa: PLC0415

    with _retention_errors():
        capsules, locations = _retention_store(stores)
        found = reads.read_capsule(
            params.registry,
            params.capsule_id,
            capsules,
            locations,
            check=partial(_check_time, stores),
            over_limits=_capsule_over_limits,
            now=datetime.now(timezone.utc),
        )
    warnings = _holds_warnings(found.record["active_legal_holds"])
    declared = _declared_binding_holds(stores, locations)
    # binding_holds_unknown is what cannot be read: while it is not empty, an empty
    # binding_holds does not say that nothing holds.
    bound = {
        "binding_holds": [hold.as_dict() for hold in declared.covering(found.item)],
        "binding_holds_unknown": [unknown.as_dict() for unknown in declared.unknown],
    }
    if bound["binding_holds"]:
        warnings.append("the legal_hold of a retention binding holds this capsule")
    if bound["binding_holds_unknown"]:
        warnings.append("the retention bindings that may hold this capsule could not be read")
    # active_legal_holds is never cut: a list cut to none would read as "no hold". The
    # binding lists keep their first rows, and the answer says it is truncated.
    answer = _cut_lists(
        {**found.record, **bound},
        most,
        "matched_bindings",
        "binding_holds",
        "binding_holds_unknown",
    )
    return replace(answer, warnings=tuple(warnings))


def _retention_plan_for_reader(stores: ReadStores, record: Any) -> Any:
    """Which runs share a subject is for ``admin``, as ``pii.status`` is."""
    code = "subject_in_retained_capsule"
    shown = _for_reader(stores, record)
    for rows in (shown["due"], shown["held"], shown["capture_capsules"]["excluded"]):
        for row in rows:
            if row.get("reason", "").startswith(f"{code}:"):
                row["reason"] = code
    return shown


def _retention_read(
    name: str,
    params: type[BaseModel],
    run: Callable[[ReadStores, Any, int], Answer],
    *stores: str,
    for_reader: Callable[[ReadStores, Any], Any] = _for_reader,
) -> ReadOperation:
    return ReadOperation(
        id=f"retention.{name}",
        slug=f"retention-{name}",
        command=f"nova retention {name}",
        params=params,
        scope=Scope.read,
        stores=("capsule_dir", "hold_ledger", "worm_locks", "retention_policy", *stores),
        for_reader=for_reader,
        run=run,
    )


_RETENTION_OPERATIONS: Final = (
    _retention_read("status", RetentionParams, _retention_status, "dek_store"),
    _retention_read(
        "plan",
        RetentionPlanParams,
        _retention_plan,
        "dek_store",
        for_reader=_retention_plan_for_reader,
    ),
    _retention_read("explain", RetentionExplainParams, _retention_explain),
)


#: Every operation, by id. ``ROUTE_SCOPES`` repeats each scope, and the router refuses to
#: be built when the two differ.
OPERATIONS: Final[dict[str, ReadOperation]] = operation_index(
    [
        *_MORE_OPERATIONS,
        *_RUN_RECORD_OPERATIONS,
        *_VERDICT_OPERATIONS,
        *_RETENTION_OPERATIONS,
        ReadOperation(
            id="label.get",
            slug="label-get",
            command="nova label get",
            params=AssetLabelParams,
            scope=Scope.read,
            stores=("asset_registry", "asset_labels"),
            run=_label_get,
        ),
        ReadOperation(
            id="label.list",
            slug="label-list",
            command="nova label list",
            params=AssetParams,
            scope=Scope.read,
            stores=("asset_registry", "asset_labels"),
            run=_label_list,
        ),
        ReadOperation(
            id="label.history",
            slug="label-history",
            command="nova label history",
            params=AssetOptionalLabelParams,
            scope=Scope.read,
            stores=("asset_labels",),
            run=_label_history,
        ),
        ReadOperation(
            id="label.status",
            slug="label-status",
            command="nova label status",
            params=AssetOptionalLabelParams,
            scope=Scope.read,
            stores=("asset_registry", "asset_labels", "protected_labels"),
            path_fields=frozenset({"evidence_ref", "policy_ref"}),
            run=_label_status,
        ),
        ReadOperation(
            id="prompt.get",
            slug="prompt-get",
            command="nova prompt get",
            params=PromptRefParams,
            scope=Scope.read,
            stores=("asset_registry",),
            run=_prompt_get,
        ),
        ReadOperation(
            id="prompt.history",
            slug="prompt-history",
            command="nova prompt history",
            params=PromptIdParams,
            scope=Scope.read,
            stores=("asset_registry",),
            run=_prompt_history,
        ),
        ReadOperation(
            id="prompt.diff",
            slug="prompt-diff",
            command="nova prompt diff",
            params=PromptDiffParams,
            scope=Scope.read,
            stores=("asset_registry",),
            run=_prompt_diff,
        ),
        ReadOperation(
            id="annotate.queue.list",
            slug="annotate-queue-list",
            command="nova annotate queue list",
            params=NoParams,
            scope=Scope.read,
            stores=("annotation_queues",),
            for_reader=_for_record_reader,
            run=_annotate_queue_list,
        ),
        ReadOperation(
            id="eval.score.config.list",
            slug="eval-score-config-list",
            command="nova eval score config list",
            params=ScoreConfigParams,
            scope=Scope.read,
            stores=("score_configs",),
            for_reader=_for_record_reader,
            run=_score_config_list,
        ),
        ReadOperation(
            id="eval.card.show",
            slug="eval-card-show",
            command="nova eval card show",
            params=CardRefParams,
            scope=Scope.read,
            stores=("eval_cards",),
            for_reader=_card_for_reader,
            run=_card_show,
        ),
        ReadOperation(
            id="eval.card.verify",
            slug="eval-card-verify",
            command="nova eval card verify",
            params=CardVerifyParams,
            scope=Scope.read,
            stores=("eval_cards",),
            for_reader=_verification_for_reader,
            run=_card_verify,
        ),
        ReadOperation(
            id="eval.score.config.get",
            slug="eval-score-config-get",
            command="nova eval score config get",
            params=ScoreConfigRefParams,
            scope=Scope.read,
            stores=("score_configs",),
            for_reader=_for_record_reader,
            run=_score_config_get,
        ),
        ReadOperation(
            id="eval.score.config.show",
            slug="eval-score-config-show",
            command="nova eval score config show",
            params=ScoreConfigNameParams,
            scope=Scope.read,
            stores=("score_configs",),
            for_reader=_for_record_reader,
            run=_score_config_show,
        ),
        ReadOperation(
            id="prompt.list",
            slug="prompt-list",
            command="nova prompt list",
            params=PromptListParams,
            scope=Scope.read,
            stores=("asset_registry",),
            run=_prompt_list,
        ),
        ReadOperation(
            id="insights",
            slug="insights",
            command="nova insights",
            params=InsightsParams,
            scope=Scope.read,
            stores=("lineage_store",),
            for_reader=_insights_for_reader,
            run=_insights,
            alone=True,
        ),
        ReadOperation(
            id="consent.verify",
            slug="consent-verify",
            command="nova consent verify",
            params=RunParams,
            scope=Scope.read,
            stores=("capsule_dir",),
            path_fields=frozenset({"capsule_path"}),
            run=_consent_verify,
        ),
        ReadOperation(
            id="hitl.context.verify",
            slug="hitl-context-verify",
            command="nova hitl context verify",
            params=RunParams,
            scope=Scope.read,
            stores=("capsule_dir",),
            for_reader=_for_record_reader,
            run=_hitl_context_verify,
        ),
        ReadOperation(
            id="embodied.odd.show",
            slug="embodied-odd-show",
            command="nova embodied odd show",
            params=RunParams,
            scope=Scope.read,
            stores=("capsule_dir",),
            run=_embodied_odd_show,
        ),
        ReadOperation(
            id="embodied.sim2real.show",
            slug="embodied-sim2real-show",
            command="nova embodied sim2real show",
            params=RunParams,
            scope=Scope.read,
            stores=("capsule_dir",),
            run=_embodied_sim2real_show,
        ),
        ReadOperation(
            id="embodied.sim2real.verify",
            slug="embodied-sim2real-verify",
            command="nova embodied sim2real verify",
            params=RunParams,
            scope=Scope.read,
            stores=("capsule_dir",),
            run=_embodied_sim2real_verify,
        ),
        ReadOperation(
            id="embodied.teleop.list",
            slug="embodied-teleop-list",
            command="nova embodied teleop list",
            params=TeleopParams,
            scope=Scope.read,
            stores=("capsule_dir",),
            run=_embodied_teleop_list,
        ),
        ReadOperation(
            id="embodied.timing.show",
            slug="embodied-timing-show",
            command="nova embodied timing show",
            params=RunParams,
            scope=Scope.read,
            stores=("capsule_dir",),
            run=_embodied_timing_show,
        ),
        ReadOperation(
            id="embodied.trajectory.verify",
            slug="embodied-trajectory-verify",
            command="nova embodied trajectory verify",
            params=RunParams,
            scope=Scope.read,
            stores=("capsule_dir",),
            run=_embodied_trajectory_verify,
        ),
        ReadOperation(
            id="model.chain.verify",
            slug="model-chain-verify",
            command="nova model chain verify",
            params=RunParams,
            scope=Scope.read,
            stores=("capsule_dir",),
            path_fields=frozenset({"attestation_ref"}),
            run=_model_chain_verify,
        ),
        ReadOperation(
            id="safety.control.show",
            slug="safety-control-show",
            command="nova safety control show",
            params=ControlParams,
            scope=Scope.read,
            stores=("capsule_dir",),
            path_fields=frozenset({"capsule"}),
            run=_safety_control_show,
        ),
        ReadOperation(
            id="safety.signal.list",
            slug="safety-signal-list",
            command="nova safety signal list",
            params=SignalParams,
            scope=Scope.read,
            stores=("capsule_dir",),
            path_fields=frozenset({"capsule"}),
            run=_safety_signal_list,
        ),
        ReadOperation(
            id="safety.tripwire.list",
            slug="safety-tripwire-list",
            command="nova safety tripwire list",
            params=TripwireParams,
            scope=Scope.read,
            stores=("capsule_dir",),
            path_fields=frozenset({"capsule"}),
            run=_safety_tripwire_list,
        ),
        ReadOperation(
            id="science.instrument.show",
            slug="science-instrument-show",
            command="nova science instrument show",
            params=RunParams,
            scope=Scope.read,
            stores=("capsule_dir",),
            run=_science_instrument_show,
        ),
        ReadOperation(
            id="science.lab.show",
            slug="science-lab-show",
            command="nova science lab show",
            params=RunParams,
            scope=Scope.read,
            stores=("capsule_dir",),
            run=_science_lab_show,
        ),
        ReadOperation(
            id="science.lab.verify",
            slug="science-lab-verify",
            command="nova science lab verify",
            params=RunParams,
            scope=Scope.read,
            stores=("capsule_dir",),
            run=_science_lab_verify,
        ),
        ReadOperation(
            id="science.receipt.verify",
            slug="science-receipt-verify",
            command="nova science receipt verify",
            params=RunParams,
            scope=Scope.read,
            stores=("capsule_dir",),
            run=_science_receipt_verify,
        ),
        ReadOperation(
            id="preservation.reseal.verify",
            slug="preservation-reseal-verify",
            command="nova preservation reseal verify",
            params=RunParams,
            scope=Scope.read,
            stores=("capsule_dir",),
            for_reader=_for_record_reader,
            run=_preservation_reseal_verify,
        ),
        ReadOperation(
            id="preservation.ltv.verify",
            slug="preservation-ltv-verify",
            command="nova preservation ltv verify",
            params=RunParams,
            scope=Scope.read,
            stores=("capsule_dir",),
            for_reader=_for_record_reader,
            run=_preservation_ltv_verify,
        ),
        ReadOperation(
            id="trust_path.verify",
            slug="trust-path-verify",
            command="nova trust-path verify",
            params=TrustPathVerifyParams,
            scope=Scope.read,
            stores=("capsule_dir",),
            path_fields=frozenset({"capsule"}),
            for_reader=_for_record_reader,
            run=_trust_path_verify,
        ),
        ReadOperation(
            id="ledger.status",
            slug="ledger-status",
            command="nova ledger status",
            params=RunParams,
            scope=Scope.read,
            stores=("capsule_dir",),
            for_reader=_for_reader,
            run=_ledger_status,
        ),
        # admin: who has a key, since when and in which tenant is about people.
        ReadOperation(
            id="pii.status",
            slug="pii-status",
            command="nova pii status",
            params=RunParams,
            scope=Scope.admin,
            stores=("capsule_dir", "dek_store"),
            path_fields=frozenset({"capsule_dir", "dek_store_path"}),
            run=_pii_status,
        ),
        ReadOperation(
            id="pricing.show",
            slug="pricing-show",
            command="nova pricing show",
            params=PricingParams,
            scope=Scope.read,
            stores=("price_catalog",),
            path_fields=frozenset({"source"}),
            run=_pricing_show,
        ),
        ReadOperation(
            id="session.list",
            slug="session-list",
            command="nova session list",
            params=NoParams,
            scope=Scope.read,
            stores=("sessions",),
            name_fields=frozenset({"capsule_ref"}),
            for_reader=partial(_for_reader, at=_SESSION_LIST_PLACES),
        run=_session_list,
        ),
        ReadOperation(
            id="view.list",
            slug="view-list",
            command="nova view list",
            params=NoParams,
            scope=Scope.read,
            stores=("saved_views",),
            for_reader=_view_list_for_reader,
        run=_view_list,
        ),
        ReadOperation(
            id="annotate.queue.show",
            slug="annotate-queue-show",
            command="nova annotate queue show",
            params=QueueParams,
            scope=Scope.read,
            stores=("annotation_queues",),
            for_reader=_for_record_reader,
            run=_annotate_queue_show,
        ),
        ReadOperation(
            id="comment.list",
            slug="comment-list",
            command="nova comment list",
            params=CommentListParams,
            scope=Scope.read,
            stores=("capsule_dir", "asset_registry", "seal_log"),
            for_reader=_for_record_reader,
            run=_comment_list,
        ),
        ReadOperation(
            id="eval.score.list",
            slug="eval-score-list",
            command="nova eval score list",
            params=ScoreListParams,
            scope=Scope.read,
            stores=("capsule_dir", "score_store", "seal_log"),
            for_reader=_for_record_reader,
            run=_eval_score_list,
        ),
        ReadOperation(
            id="experiment.list",
            slug="experiment-list",
            command="nova experiment list",
            params=NoParams,
            scope=Scope.read,
            stores=("experiment_store",),
            for_reader=_for_record_reader,
            run=_experiment_list,
        ),
        ReadOperation(
            id="experiment.show",
            slug="experiment-show",
            command="nova experiment show",
            params=ExperimentParams,
            scope=Scope.read,
            stores=("experiment_store",),
            for_reader=_for_record_reader,
            run=_experiment_show,
        ),
        ReadOperation(
            id="experiment.compare",
            slug="experiment-compare",
            command="nova experiment compare",
            params=CompareParams,
            scope=Scope.read,
            stores=("experiment_store", "capsule_dir", "score_store"),
            for_reader=_for_record_reader,
            run=_experiment_compare,
        ),
        ReadOperation(
            id="jobs.list",
            slug="jobs-list",
            command="nova jobs list",
            params=JobListParams,
            scope=Scope.read,
            stores=("replay_jobs",),
            for_reader=_for_job_reader,
            run=_jobs_list,
        ),
        ReadOperation(
            id="jobs.status",
            slug="jobs-status",
            command="nova jobs status",
            params=JobParams,
            scope=Scope.read,
            stores=("replay_jobs",),
            for_reader=_for_job_reader,
            run=_jobs_status,
        ),
    ]
)
