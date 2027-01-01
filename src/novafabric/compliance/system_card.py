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
"""Auto-generated, sealed system/audit card (ADR-0085, gap-014).

A *system card* (src-807) / *audit card* (src-808) is a single document that
summarizes an AI run by assembling facts from the run capsule, its eval result,
its scores, and its lineage subgraph. It is **generated, never hand-written** — every field
is derived from on-disk facts at generation time, so the card cannot drift from
the capsule it describes.

The card is **sealed** by reusing the existing DSSE / Ed25519 signing path
(``novafabric.evidence.intoto`` + ``novafabric.evidence.signing``). No new crypto
is implemented here: the card is the DSSE subject, wrapped in an in-toto Statement,
and verifies with the same ``dsse_verify`` + ``verify_with_pem`` path used for
Evidence Bundles (ADR-0011).
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from importlib.metadata import version as _pkg_version
from pathlib import Path
from typing import Any

from novafabric._capsule_fs import read_required_capsule_member
from novafabric._lines import split_lines
from novafabric.compliance._card_scores import SystemCardError as SystemCardError
from novafabric.compliance._card_scores import card_scores
from novafabric.compliance.export._seal_guard import sealed_view
from novafabric.eval.scores import SCORES_FILENAME
from novafabric.evidence.intoto import dsse_sign, make_intoto_statement
from novafabric.registry.runs_cache import run_id_of

SYSTEM_CARD_PREDICATE_TYPE = "https://novafabric.io/system-card/v0"


def _nova_version() -> str:
    try:
        return _pkg_version("novafabric")
    except Exception:  # pragma: no cover - packaging edge case
        return "0.0.0"


class SystemCardGenerator:
    """Assemble and seal a system/audit card from capsule + eval + lineage facts."""

    def build_card(self, capsule_dir: Path) -> dict[str, Any]:
        """Build the card dict from on-disk facts under *capsule_dir*.

        Reads ``capsule.yaml`` (required), ``eval_result.json`` (optional),
        ``lineage.jsonl`` (optional), and the run's scores: ``scores.jsonl`` and the
        score store (:func:`~novafabric.compliance._card_scores.card_scores`). A
        broken seal is refused; files added after sealing are not read, except
        ``scores.jsonl``, whose records the card marks as not covered.
        Missing optional inputs degrade cleanly.
        Any of them that is present but unusable (a link, FIFO, directory)
        raises :class:`~novafabric._capsule_fs.CapsuleRequiredFileError`: a
        signed card never states facts read from an empty stand-in. A
        ``capsule.yaml`` that is not a YAML mapping, an ``eval_result.json``
        that is not a JSON object, or a ``model-calls.jsonl`` or ``lineage.jsonl`` line
        that is not one, or a score log line that is not a Score, raises
        :class:`SystemCardError`:
        a corrupt input is not an absent one, so it is never signed as "run unknown",
        "no evaluation" or "no scores".
        """
        with sealed_view(capsule_dir, read_apart=(SCORES_FILENAME,)) as view:
            card = self._facts(view)
            card["scores"] = card_scores(capsule_dir, view)
        return card

    def _facts(self, capsule_dir: Path) -> dict[str, Any]:
        manifest = self._load_manifest(capsule_dir)
        models, providers = self._models_from_calls(capsule_dir)

        card: dict[str, Any] = {
            "schema_version": "0.1.0",
            "card_type": "system-audit",
            "run_id": run_id_of(manifest, capsule_dir.name, absent="unknown"),
            # Capture never writes `model` into capsule.yaml, so the card said "unknown" for
            # every captured run; the models the run actually called are read from
            # model-calls.jsonl (review compliance-privacy-23).
            "model": {
                "name": manifest.get("model")
                or manifest.get("model_id")
                or (", ".join(models) if models else "unknown"),
                "models": models,
                "provider": manifest.get("provider") or ", ".join(providers),
                "version": manifest.get("model_version", ""),
            },
            "evaluation": self._eval_facts(capsule_dir),
            "lineage": {"edge_count": self._lineage_edge_count(capsule_dir)},
            "generated_by": {"tool": "novafabric", "version": _nova_version()},
            "generated_at": datetime.now(timezone.utc).isoformat(),
        }
        return card

    def seal_card(self, card: dict[str, Any], signer: Any) -> dict[str, Any]:
        """Wrap *card* in a signed DSSE envelope using the existing signer.

        ``signer`` must satisfy the ``dsse_sign`` protocol (``sign(bytes) -> bytes``
        and ``keyid: str``), e.g. ``novafabric.evidence.signing.LocalSigner``.

        The card is canonicalized, sha256'd, and used as the in-toto Statement
        subject; the card itself is the statement predicate. No new crypto.
        """
        canonical = json.dumps(card, sort_keys=True, separators=(",", ":")).encode()
        card_digest = "sha256:" + hashlib.sha256(canonical).hexdigest()
        statement = make_intoto_statement(
            predicate_type=SYSTEM_CARD_PREDICATE_TYPE,
            subject_name=f"system-card/{card.get('run_id', 'unknown')}",
            subject_sha256=card_digest,
            predicate=card,
        )
        return dsse_sign(statement, signer)

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _load_manifest(self, capsule_dir: Path) -> dict[str, Any]:
        import yaml

        from novafabric import _bounded_yaml  # noqa: PLC0415

        text = read_required_capsule_member(
            capsule_dir / "capsule.yaml", operation="compliance export"
        )
        if text is None:
            # capsule.yaml is required: a signed card for "run unknown" states nothing true.
            raise SystemCardError(
                f"{capsule_dir} has no capsule.yaml; refusing to sign a card for an unknown run"
            )
        try:
            data = _bounded_yaml.safe_load(text)
        except yaml.YAMLError as exc:
            raise SystemCardError(
                f"{capsule_dir}/capsule.yaml is not valid YAML; refusing to sign a card from it"
            ) from exc
        if not isinstance(data, dict):
            # An empty or non-mapping manifest used to become "run unknown" and was signed.
            raise SystemCardError(
                f"{capsule_dir}/capsule.yaml is not a YAML mapping; "
                "refusing to sign a card for an unknown run"
            )
        return data

    def _models_from_calls(self, capsule_dir: Path) -> tuple[list[str], list[str]]:
        """Distinct models and providers named by ``model-calls.jsonl``, in first-seen order.

        Raises:
            SystemCardError: a line is not a JSON object, so the card could leave a model
                out of what it signs.
        """
        text = read_required_capsule_member(
            capsule_dir / "model-calls.jsonl", operation="compliance export"
        ) or ""
        models: list[str] = []
        providers: list[str] = []
        for number, line in enumerate(split_lines(text), start=1):
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except (ValueError, RecursionError):
                row = None
            if not isinstance(row, dict):
                raise SystemCardError(
                    f"{capsule_dir}/model-calls.jsonl line {number} is not a JSON object; "
                    "refusing to sign a card that may omit a model"
                )
            model = row.get("gen_ai.response.model") or row.get("gen_ai.request.model")
            provider = row.get("gen_ai.system")
            if isinstance(model, str) and model and model not in models:
                models.append(model)
            if isinstance(provider, str) and provider and provider not in providers:
                providers.append(provider)
        return models, providers

    def _eval_facts(self, capsule_dir: Path) -> dict[str, Any] | None:
        capsule_text = read_required_capsule_member(
            capsule_dir / "eval_result.json", operation="compliance export"
        )
        if capsule_text is None:
            return None
        # Present but corrupt is not absent: returning None here signed "no evaluation"
        # for a run whose eval result could not be read (and a JSON list crashed on .get).
        try:
            data = json.loads(capsule_text)
        except (ValueError, RecursionError) as exc:
            raise SystemCardError(
                f"{capsule_dir}/eval_result.json is not valid JSON; "
                "refusing to sign a card that omits its evaluation"
            ) from exc
        if not isinstance(data, dict):
            raise SystemCardError(
                f"{capsule_dir}/eval_result.json is not a JSON object; "
                "refusing to sign a card that omits its evaluation"
            )
        return {
            "suite_id": data.get("suite_id"),
            "passed": data.get("passed"),
            "metrics": data.get("metrics", []),
            # Carry version pins forward if the eval result recorded them (ADR-0085).
            "asset_version": data.get("asset_version"),
            "dataset_version": data.get("dataset_version"),
        }

    def _lineage_edge_count(self, capsule_dir: Path) -> int:
        capsule_text = read_required_capsule_member(
            capsule_dir / "lineage.jsonl", operation="compliance export"
        ) or ""
        count = 0
        for number, line in enumerate(split_lines(capsule_text), start=1):
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except (ValueError, RecursionError):
                row = None
            if not isinstance(row, dict):
                raise SystemCardError(
                    f"{capsule_dir}/lineage.jsonl line {number} is not a JSON object; "
                    "refusing to sign a card that counts it as an edge"
                )
            count += 1
        return count
