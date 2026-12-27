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

"""Per-item dataset-experiment runner (ADR-0120 D2).

Iterates a pinned dataset, executes the target command once per item through the
**existing** :class:`~novafabric.capture.orchestrator.CaptureOrchestrator` (one
Run Capsule per item — the capsule invariant is untouched), writes the ADR-0108
dataset-provenance facet into each item capsule (so per-item contamination checks
keep working), scores each capsule with the built-in **zero-token** exact-match
``code`` scorer (ADR-0099 — no model call, ever), and returns a finalized,
content-hashed :class:`~novafabric.eval.experiment.Experiment`.

Command templating: any argument containing ``{input}``, ``{item_id}``, or
``{expected}`` has the placeholder substituted with the item's value before
capture. A command with no placeholders simply runs once per item unchanged.

The record's ``item_counts`` says how many items were attempted, errored, not
evaluated and scored, so an aggregate over the scored ones cannot read as all.

Errored items (non-zero exit or a failed spawn) are recorded with
``status: error``, excluded from scoring and from every aggregate — the
experiment still finalizes; partial results are honest evidence, not a hard
failure (spec §Edge cases).
"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Callable, Sequence

from novafabric._capsule_fs import CapsuleEntryError, read_capsule_file
from novafabric.capsule._manifest_write import SealedCapsuleError
from novafabric.eval.card import EvalCard, card_digest
from novafabric.eval.dataset_provenance import DatasetProvenanceFacet, write_facet
from novafabric.eval.experiment import (
    Experiment,
    ExperimentError,
    ExperimentTarget,
    ItemRun,
    ItemRunStatus,
    MetricAggregate,
    count_items,
    finalize_experiment,
)
from novafabric.eval.experiment_dataset import DatasetItem, LoadedDataset
from novafabric.eval.score_config import ScoreConfig, validate_score_against_config
from novafabric.eval.score_config_pin import pinned_ref, resolve_score_config_pin
from novafabric.eval.score_store import (
    ScoreSealBrokenError,
    ScoreStoreError,
    append_capsule_score,
)
from novafabric.eval.scores import (
    Score,
    ScoreSource,
    ScoreValueType,
)
from novafabric.eval.significance import wilson_interval

_log = logging.getLogger(__name__)

#: ``ItemRun.not_scored`` for an item whose output a masker changed.
NOT_SCORED_MASKED_OUTPUT = "masked_output"

#: Default boolean metric emitted by the built-in exact-match scorer.
DEFAULT_METRIC = "exact_match"

#: Built-in ``code`` evaluator card for the offline exact-match scorer. Like the
#: NF-009 offline cards it carries no signature; its digest is the
#: reproducibility key stamped onto every emitted score.
EXACT_MATCH_CARD = EvalCard(
    card_id="nf-experiment-exact-match",
    name="Experiment Exact Match",
    version="1.0.0",
    source=ScoreSource.CODE,
)


_PLACEHOLDER_RE = re.compile(r"\{(input|item_id|expected)\}")


def render_command(command: Sequence[str], item: DatasetItem) -> list[str]:
    """Substitute ``{input}``/``{item_id}``/``{expected}`` placeholders per item.

    One pass per argument: substituted text is never scanned again, so an input
    that contains the text ``{expected}`` cannot pull the reference answer into
    the command.
    """
    values = {
        "input": item.input_text(),
        "item_id": item.item_id,
        "expected": item.expected or "",
    }
    return [_PLACEHOLDER_RE.sub(lambda m: values[m.group(1)], arg) for arg in command]


#: Largest recorded stdout the exact-match scorer reads. A larger one is refused
#: (``CapsuleFileTooLargeError``) and the item is recorded as an error, never read
#: whole into memory.
_MAX_SCORED_STDOUT_BYTES = 64 * 1024 * 1024


def _capsule_stdout(capsule_dir: Path) -> str | None:
    """The capsule's recorded stdout as text; ``None`` when it is not UTF-8.

    Capture stores the workload's stdout as raw bytes, so a workload that prints
    a non-UTF-8 byte raised ``UnicodeDecodeError`` here and aborted the whole
    experiment. A link, FIFO or over-size file raises ``CapsuleEntryError``
    (handled by the caller as an errored item); a missing file is empty output.
    """
    try:
        raw = read_capsule_file(
            capsule_dir,
            "outputs/stdout.txt",
            operation="experiment exact-match scoring",
            max_bytes=_MAX_SCORED_STDOUT_BYTES,
        )
    except FileNotFoundError:
        return ""
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return None


def _output_masked(capsule_dir: Path) -> bool:
    """Whether the scored output may not be what the program printed.

    True when a masker changed or withheld part of stdout, and when the capsule's
    redaction proof cannot be read, so that cannot be ruled out.
    """
    from novafabric.replay._fidelity import load_proof, masker_touched

    proof = load_proof(capsule_dir)
    return proof is None or masker_touched(proof, "outputs/stdout.txt")


def _score_exact_match(capsule_dir: Path, run_id: str, item: DatasetItem, metric: str) -> Score:
    """Boolean exact-match Score over the capsule's recorded stdout (zero-token).

    Output that is not UTF-8 text cannot equal the expected text: it scores False.
    """
    from novafabric.evidence.merkle import capsule_merkle_root

    stdout = _capsule_stdout(capsule_dir)
    passed = stdout is not None and stdout.strip() == (item.expected or "").strip()
    return Score(
        subject=capsule_merkle_root(capsule_dir),
        subject_kind="capsule",
        name=metric,
        value=passed,
        value_type=ScoreValueType.BOOLEAN,
        source=ScoreSource.CODE,
        evaluator_id=EXACT_MATCH_CARD.card_id,
        eval_card_digest=card_digest(EXACT_MATCH_CARD),
        run_id=run_id,
    )


def compute_aggregates(
    scores: Sequence[Score], confidence: float = 0.95
) -> list[MetricAggregate]:
    """Per-metric aggregates over item scores (spec §MetricAggregate).

    Boolean metrics reduce to ``pass_rate`` with an ADR-0080 Wilson band;
    numeric metrics reduce to ``mean`` (``wilson: null``). Categorical scores
    are skipped (no v0 reducer). A metric name carrying both boolean and
    numeric scores is an error — the aggregate would be meaningless.
    """
    by_metric: dict[str, list[Score]] = {}
    for score in scores:
        by_metric.setdefault(score.name, []).append(score)

    aggregates: list[MetricAggregate] = []
    for metric in sorted(by_metric):
        group = [s for s in by_metric[metric] if s.value_type is not ScoreValueType.CATEGORICAL]
        if not group:
            continue
        value_types = {s.value_type for s in group}
        if len(value_types) > 1:
            raise ExperimentError(
                f"metric {metric!r} mixes boolean and numeric scores; cannot aggregate"
            )
        if group[0].value_type is ScoreValueType.BOOLEAN:
            successes = sum(1 for s in group if s.value)
            n = len(group)
            aggregates.append(
                MetricAggregate(
                    metric=metric,
                    value_type="boolean",
                    reducer="pass_rate",
                    value=successes / n,
                    n=n,
                    wilson=wilson_interval(successes, n, confidence),
                )
            )
        else:
            values = [float(s.value) for s in group]
            aggregates.append(
                MetricAggregate(
                    metric=metric,
                    value_type="numeric",
                    reducer="mean",
                    value=sum(values) / len(values),
                    n=len(values),
                    wilson=None,
                )
            )
    return aggregates


def run_experiment(
    dataset: LoadedDataset,
    command: Sequence[str],
    *,
    target: ExperimentTarget,
    metric: str = DEFAULT_METRIC,
    runs_dir: Path | None = None,
    score_config_ref: str | None = None,
    labels: dict[str, str] | None = None,
    baseline_experiment_id: str | None = None,
    timeout_s: float | None = None,
    score_config_db_path: Path | None = None,
    on_score_refused: Callable[[str, str], None] | None = None,
) -> Experiment:
    """Run *command* across every dataset item; return a finalized record (D2).

    One Run Capsule per item via the existing capture orchestrator; the ADR-0108
    provenance facet is written into each capsule; items with an ``expected``
    value get a boolean exact-match ``code`` score (ADR-0099, additive), in the
    capsule's ``scores.jsonl`` or, when the capsule is sealed, in the score store
    (:mod:`novafabric.eval.score_store`). Zero-token by construction.

    *score_config_ref* (``name``, ``name@version``, or ``sha256:<hex>``) pins the
    aggregate to an immutable ADR-0117 ``ScoreConfig`` (D4): it is resolved
    read-only against the local catalog **before any item runs**, every emitted
    score is validated against it, and the record stores the resolved
    ``name@version`` plus its ``score_config_digest``. An unresolvable or
    mismatched ref raises :class:`~novafabric.eval.score_config_pin.ScoreConfigPinError`
    (never silently dropped). ``None`` ⇒ no pin, exactly the pre-P4 behavior.

    Each item capsule is masked by the project's ``.novafabric/masking.yaml``
    (ADR-0135), as ``nova capture`` in the same directory would mask it. An item
    whose output a masker changed is not scored (``ItemRun.not_scored``): the
    expected text cannot be compared with what was stored, so it is neither a pass
    nor a fail, and no aggregate counts it. A config or masker that cannot be
    loaded raises ``MaskingConfigError`` / ``MaskerRegistrationError`` before any
    item runs.

    A capsule whose seal does not verify takes no score: the item keeps its result and its
    ``score_id``, nothing is stored, and *on_score_refused* is told the item id and why.
    """
    from novafabric.capture.orchestrator import CaptureOrchestrator
    from novafabric.masking import load_project_pipeline

    masking = load_project_pipeline()
    pin: ScoreConfig | None = None
    if score_config_ref is not None:
        pin = resolve_score_config_pin(
            score_config_ref,
            metric=metric,
            value_type=ScoreValueType.BOOLEAN,  # the built-in exact-match scorer
            db_path=score_config_db_path,
        )

    facet_base = DatasetProvenanceFacet(
        name=dataset.dataset_ref.name,
        version=dataset.dataset_ref.version,
        dataset_hash=dataset.dataset_ref.dataset_hash,
        split_hash=dataset.dataset_ref.split_hash,
    )

    facet_errors: list[Exception] = []

    def _add_facet(capsule_dir: Path) -> None:
        try:
            write_facet(capsule_dir, facet_base)
        except Exception as exc:  # noqa: BLE001 -- raised once the capsule is sealed
            facet_errors.append(exc)

    runs: list[ItemRun] = []
    collected: list[Score] = []
    for item in dataset.items:
        # One pipeline per capsule: its match_hash key must not link two of them.
        orchestrator = CaptureOrchestrator(
            base_dir=runs_dir,
            masking_pipeline=None if masking is None else masking.fresh(),
            maskers_resolved=True,
        )
        try:
            result = orchestrator.run(
                command=render_command(command, item),
                timeout_s=timeout_s,
                before_seal=_add_facet,
            )
        except Exception:  # noqa: BLE001 — an unspawnable item is evidence, not a crash
            runs.append(
                ItemRun(
                    item_id=item.item_id,
                    capsule_ref="unavailable",
                    score_ids=[],
                    status=ItemRunStatus.ERROR,
                )
            )
            continue

        if facet_errors:
            raise facet_errors[0]
        if result.exit_code != 0:
            runs.append(
                ItemRun(
                    item_id=item.item_id,
                    capsule_ref=str(result.capsule_dir),
                    score_ids=[],
                    status=ItemRunStatus.ERROR,
                )
            )
            continue

        score_ids: list[str] = []
        if item.expected is not None and masking is not None and _output_masked(
            result.capsule_dir
        ):
            runs.append(
                ItemRun(
                    item_id=item.item_id,
                    capsule_ref=str(result.capsule_dir),
                    status=ItemRunStatus.OK,
                    not_scored=NOT_SCORED_MASKED_OUTPUT,
                )
            )
            continue
        if item.expected is not None and result.stdout_incomplete:
            # Part of the scored stream is not in the capsule: comparing what is left with
            # the expected text would report a mismatch the program did not make.
            _log.warning(
                "experiment item %s not scored: its recorded stdout is incomplete",
                item.item_id,
            )
            runs.append(
                ItemRun(
                    item_id=item.item_id,
                    capsule_ref=str(result.capsule_dir),
                    score_ids=[],
                    status=ItemRunStatus.ERROR,
                )
            )
            continue
        if item.expected is not None:
            try:
                score = _score_exact_match(result.capsule_dir, result.run_id, item, metric)
            except CapsuleEntryError as exc:
                # The workload left a link (or FIFO) in its own capsule: the
                # subject root is refused, so the item is an error, not a score.
                _log.warning(
                    "experiment item %s not scored: %s", item.item_id, exc
                )
                runs.append(
                    ItemRun(
                        item_id=item.item_id,
                        capsule_ref=str(result.capsule_dir),
                        score_ids=[],
                        status=ItemRunStatus.ERROR,
                    )
                )
                continue
            if pin is not None:
                validate_score_against_config(score, pin)
            try:
                append_capsule_score(result.capsule_dir, score)
            except ScoreSealBrokenError as exc:
                # The run's result stands; only the store entry is not written. The
                # score_id stays recorded, so a comparison fails on the missing record.
                # A caller that is told says it once, after the result.
                if on_score_refused is not None:
                    on_score_refused(item.item_id, str(exc))
                else:
                    _log.warning("experiment item %s: score not stored: %s", item.item_id, exc)
            except (ScoreStoreError, SealedCapsuleError) as exc:
                # The score has nowhere to go without changing sealed bytes: an
                # error item, as for a link left in the capsule.
                _log.warning("experiment item %s not scored: %s", item.item_id, exc)
                runs.append(
                    ItemRun(
                        item_id=item.item_id,
                        capsule_ref=str(result.capsule_dir),
                        score_ids=[],
                        status=ItemRunStatus.ERROR,
                    )
                )
                continue
            collected.append(score)
            score_ids.append(score.score_id)
        runs.append(
            ItemRun(
                item_id=item.item_id,
                capsule_ref=str(result.capsule_dir),
                score_ids=score_ids,
                status=ItemRunStatus.OK,
            )
        )

    experiment = Experiment(
        dataset_ref=dataset.dataset_ref,
        target=target,
        runs=runs,
        aggregate=compute_aggregates(collected),
        item_counts=count_items(runs),
        status="running",
        score_config_ref=None if pin is None else pinned_ref(pin),
        score_config_digest=None if pin is None else pin.content_digest,
        baseline_experiment_id=baseline_experiment_id,
        labels=labels or {},
    )
    return finalize_experiment(experiment)
