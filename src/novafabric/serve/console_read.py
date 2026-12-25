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
import re
import sqlite3
import time
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, Final, Literal, TypeVar
from urllib.parse import urlsplit

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from novafabric._safe_path import is_safe_path_segment
from novafabric.registry.read_only import RowLimit, read_registry
from novafabric.serve.authz import Scope
from novafabric.serve.reader_text import Position, clean_record, clean_text, shows_all
from novafabric.serve.reports import MAX_LISTED_ROWS
from novafabric.serve.tenancy import STORE_TENANCY
from novafabric.support_bundle._redact import REDACTED

__all__ = [
    "MAX_RESPONSE_BYTES",
    "OPERATIONS",
    "Answer",
    "ReadNotFoundError",
    "ReadOperation",
    "ReadStores",
    "ReadTooLargeError",
    "operation_index",
]

#: The largest answer sent, in bytes.
MAX_RESPONSE_BYTES: Final = 4 * 1024 * 1024
#: Kept free of it for what is around the rows.
_ENVELOPE_BYTES: Final = 64 * 1024
#: The largest stored prompt version that is read, also to compare it.
_MAX_PROMPT_BYTES: Final = MAX_RESPONSE_BYTES

if TYPE_CHECKING:
    from novafabric.cli.hitl import Manifest

_T = TypeVar("_T")


class ReadNotFoundError(Exception):
    """What the parameters name does not exist. The message is safe for a caller."""


class ReadTooLargeError(Exception):
    """What was asked for is over the size that is read or sent."""


class ReadLimitError(ReadTooLargeError):
    """A run's ``capsule.yaml`` is over the read limit of this request."""


@dataclass(frozen=True)
class ReadStores:
    """Where this server's stores are. A request cannot choose one."""

    registry: Path
    sessions: Path
    views: Path
    #: The directory whose ``.novafabric/`` holds the project's price catalog.
    project: Path
    user_config: Path
    #: The server's capsule directory. A run is found in it by id only.
    capsules: Path | None = None
    #: The ``time.monotonic()`` until which the answer is waited for.
    deadline: float | None = None
    #: The ``nova server`` configuration that the server card describes.
    server_config: Path | None = None

    @classmethod
    def of_this_server(
        cls, db_path: Path | None = None, *, capsules: Path | None = None
    ) -> ReadStores:
        """The locations the ``nova`` commands use when they are started here, now."""
        from novafabric.cost.pricing_catalog import user_catalog_dir  # noqa: PLC0415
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
            capsules=capsules.absolute() if capsules is not None else None,
            server_config=server_config,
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
    #: Of each list in the answer.
    max_rows: int = MAX_LISTED_ROWS
    timeout_seconds: float = 10.0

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


def _day(value: str) -> str:
    date.fromisoformat(value)
    return value


_Text = Annotated[str, Field(min_length=1, max_length=_MAX_TEXT), AfterValidator(_not_a_path)]
_Asset = Annotated[_Text, AfterValidator(_asset)]
_Label = Annotated[_Text, AfterValidator(_label_name)]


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


class PricingParams(_Params):
    model_id: _Text
    at: (
        Annotated[str, Field(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$"), AfterValidator(_day)]
        | None
    ) = Field(
        default=None, description="The day whose price is wanted, YYYY-MM-DD (default: today)"
    )


class RunParams(_Params):
    run_id: Annotated[_Text, Field(max_length=128)] = Field(
        description="The id of a run in this server's capsule directory"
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


def _cut(rows: Iterable[_T], most: int) -> tuple[list[_T], bool]:
    """The first rows, at most *most* and what one answer can hold, and whether more exist."""
    kept: list[_T] = []
    room = MAX_RESPONSE_BYTES - _ENVELOPE_BYTES
    for row in rows:
        room -= len(json.dumps(row)) + 2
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
    from novafabric.eval.score_config_catalog import _ensure_table  # noqa: PLC0415
    from novafabric.registry.labels import ensure_label_schema  # noqa: PLC0415
    from novafabric.registry.protected_labels import ensure_protected_schema  # noqa: PLC0415
    from novafabric.registry.store import init_schema  # noqa: PLC0415

    schemas = (
        init_schema,
        ensure_label_schema,
        ensure_protected_schema,
        _ensure_tables,
        _ensure_table,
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
    found = iter_sessions(stores.sessions, follow_links=False)
    read = list(itertools.islice(found, most))
    kept, cut = _cut((m.to_json_dict() for m in read if m is not None), most)
    more = cut or next(found, _END) is not _END
    return Answer(kept, more, _unreadable(read.count(None), "session"))


_END: Final = object()


def _run_manifest(stores: ReadStores, run_id: str) -> Manifest:
    """``capsule.yaml`` of the run *run_id*, as the ``--capsule`` commands read it.

    The directory comes from the server's one resolver, which raises the
    :class:`~fastapi.HTTPException` that every run route answers with.
    """
    from novafabric.cli.hitl import CapsuleLoadError, read_manifest_dir  # noqa: PLC0415
    from novafabric.diff._engine import (  # noqa: PLC0415
        ComparisonTooLargeError,
        ReadLimits,
        manifest_reader,
    )
    from novafabric.serve.capsule_access import (  # noqa: PLC0415
        manifest_limits,
        resolve_capsule,
    )

    if stores.capsules is None:
        raise ReadNotFoundError("this server has no capsule directory")
    directory = resolve_capsule(run_id, stores.capsules)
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


def _cut_lists(record: dict[str, Any], most: int, *keys: str) -> Answer:
    """*record* with each list in *keys* cut as every list of an answer is."""
    truncated = False
    for key in keys:
        record[key], cut = _cut(record[key], most)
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


def _lab_of(stores: ReadStores, run_id: str) -> Any:
    """The declared lab provenance of the run; ``None`` when it recorded none."""
    from novafabric.science.lab import lab_from_capsule  # noqa: PLC0415
    from novafabric.science.provenance import ScienceProvenanceError  # noqa: PLC0415

    manifest = _run_manifest(stores, run_id)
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
    facets = manifest.data.get("facets")
    block = facets.get(FACET_NAME) if isinstance(facets, dict) else None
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
    facets = manifest.data.get("facets")
    embodied = facets.get("embodied") if isinstance(facets, dict) else None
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


def _view_list(stores: ReadStores, params: NoParams, most: int) -> Answer:
    from novafabric.views import count_view_files, list_views, view_summary  # noqa: PLC0415

    files = count_view_files(stores.views, follow_links=False)
    views, _ = list_views(stores.views, most=most, follow_links=False)
    kept, cut = _cut(map(view_summary, views), most)
    unreadable = max(0, min(files, most) - len(views))
    return Answer(kept, cut or files > most, _unreadable(unreadable, "view file"))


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


def _trend_for_reader(stores: ReadStores, record: Any) -> Any:
    # The one part of a report that a user wrote: the predicates of the saved view.
    if "filters" not in record:
        return record
    return {**record, "filters": _for_reader(stores, record["filters"])}


def _view_for_reader(stores: ReadStores, record: Any) -> Any:
    from novafabric.views.model import view_definition  # noqa: PLC0415

    shown = _for_reader(stores, record, at=_VIEW_PLACES)
    check = partial(_check_time, stores)
    if not shows_all(view_definition(record["view"]), shown["view"], check=check):
        shown["view_hash"] = REDACTED  # it would confirm a guess of what is withheld
    return shown


def _view_list_for_reader(stores: ReadStores, record: Any) -> Any:
    from novafabric.views import list_views, view_hash  # noqa: PLC0415
    from novafabric.views.model import view_definition  # noqa: PLC0415

    # A summary leaves the query out, so which hashes may be shown is read off the files.
    views, _ = list_views(stores.views, most=MAX_LISTED_ROWS, follow_links=False)
    whole = set()
    for view in views:
        definition = view_definition(view.to_document())
        if _for_reader(stores, definition) == definition:
            whole.add(view_hash(view))
    shown = _for_reader(stores, record)
    for item in shown:
        if item["view_hash"] not in whole:
            item["view_hash"] = REDACTED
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


def _search(stores: ReadStores, params: SearchParams, most: int) -> Answer:
    from novafabric.query.content_index import (  # noqa: PLC0415
        PartialRuns,
        fts5_available,
        has_content_index,
        partly_indexed_runs,
        search_content,
        search_record,
    )
    from novafabric.registry.runs_cache import ensure_runs_cache  # noqa: PLC0415

    if not fts5_available():
        raise ReadNotFoundError("content search needs SQLite FTS5, which this server lacks")

    def query(conn: sqlite3.Connection) -> dict[str, Any]:
        if not has_content_index(conn):
            return search_record([], False, PartialRuns(0, []))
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


def _session_show(stores: ReadStores, params: SessionParams, most: int) -> Answer:
    from novafabric.session.manifest import (  # noqa: PLC0415
        SessionIntegrityError,
        SessionNotFoundError,
        load_session,
        parse_capsule_ref,
    )
    from novafabric.session.view import resolve_members, session_record  # noqa: PLC0415

    refused: set[str] = set()

    def locate(member: Any) -> list[Path]:
        _check_time(stores)
        directories = _member_dirs(stores, params.session_id, member.run_id, refused)
        if any(_over_manifest_limits(found, ("capsule.yaml",)) for found in directories):
            raise ReadLimitError("a member's capsule.yaml is over the read limit")
        return directories

    try:
        manifest = load_session(params.session_id, stores.sessions, follow_links=False)
        resolved = resolve_members(manifest, stores.sessions, locate=locate)
        recorded = any(
            r.status == "missing" and parse_capsule_ref(r.member.capsule_ref)[0]
            for r in resolved
        )
    except SessionNotFoundError as exc:
        raise ReadNotFoundError("there is no session with this id") from exc
    except SessionIntegrityError as exc:
        raise ValueError("the session cannot be used") from exc

    record = session_record(manifest, resolved)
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

    try:
        path = resolve_view_file(
            params.name,
            stores.views,
            follow_links=False,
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
    from novafabric.trend import TrendError, build_trend_report  # noqa: PLC0415
    from novafabric.views.errors import ViewNotFoundError, ViewScanLimitError  # noqa: PLC0415

    if stores.capsules is None or not stores.capsules.is_dir():
        raise ReadNotFoundError("this server has no capsule directory")
    def admit(capsule: Path) -> str | None:
        _check_time(stores)
        sealed = entry_exists(capsule, SEALED_ENVELOPE)
        if _over_manifest_limits(capsule, (SEALED_ENVELOPE,) if sealed else MANIFEST_NAMES):
            return "its manifest is over this server's read limit"
        return None

    try:
        report = build_trend_report(
            stores.capsules,
            **params.model_dump(),
            views_dir=stores.views,
            follow_view_links=False,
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


#: Every operation, by id. ``ROUTE_SCOPES`` repeats each scope, and the router refuses to
#: be built when the two differ.
OPERATIONS: Final[dict[str, ReadOperation]] = operation_index(
    [
        *_MORE_OPERATIONS,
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
            run=_annotate_queue_list,
        ),
        ReadOperation(
            id="eval.score.config.list",
            slug="eval-score-config-list",
            command="nova eval score config list",
            params=ScoreConfigParams,
            scope=Scope.read,
            stores=("score_configs",),
            run=_score_config_list,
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
    ]
)
