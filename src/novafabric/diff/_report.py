from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class DiffReport:
    run_a_id: str
    run_b_id: str
    env_changes: list[dict[str, Any]] = field(default_factory=list)
    model_call_pairs: list[dict[str, Any]] = field(default_factory=list)
    tool_call_pairs: list[dict[str, Any]] = field(default_factory=list)
    output_changes: list[dict[str, Any]] = field(default_factory=list)
    #: Recorded assets (``assets.jsonl``) added, removed or at another version
    #: or content hash (``diff._assets``).
    asset_changes: list[dict[str, Any]] = field(default_factory=list)
    #: Assets both runs recorded with a version unresolved on either side.
    assets_not_comparable: list[str] = field(default_factory=list)
    #: Non-blank record lines the engine could not read (not UTF-8, not JSON, or
    #: not a JSON object), per side (``a``/``b``) and per record file. They take
    #: no part in the comparison, so a non-zero count means it is incomplete.
    skipped_malformed_lines: dict[str, dict[str, int]] = field(
        default_factory=lambda: {
            side: {"model_calls": 0, "tool_calls": 0} for side in ("a", "b")
        }
    )
    #: Issue #74: the earliest changed, added or removed model or tool call
    #: (``diff._first_divergence.first_divergence``), or None when the two
    #: runs' calls agree. Environment and output changes are not events.
    first_divergence: dict[str, Any] | None = None
    #: Streams (``model_calls``, ``tool_calls``) too long to align exactly: which
    #: calls are paired there, and so the counts, may differ from an exact
    #: alignment (``diff._align.MAX_MATCH_WORK``). Empty when exact.
    approximate_alignment: list[str] = field(default_factory=list)
    #: Sides (``a``/``b``) whose capture stopped before it finished
    #: (``novafabric._capsule_incomplete``): records may be missing from them.
    incomplete_captures: list[str] = field(default_factory=list)
    #: Sides (``a``/``b``) whose ``capture-health.json`` counts model or tool calls that
    #: were not recorded: ``model_calls`` / ``tool_calls`` (with ``*_uncertain`` for the
    #: part not known to be lost), or ``report_unreadable`` when the report cannot say.
    records_not_captured: dict[str, dict[str, int]] = field(default_factory=dict)
    #: Request settings one side of a pair did not record in comparable form (an older
    #: capsule, a value with no JSON form, no digest key). A note only, as :attr:`not_recorded`.
    request_settings_not_compared: list[str] = field(default_factory=list)
    #: Request settings whose two digests were made under different content-digest keys.
    #: A note only: CI runners rarely keep a key, and they are neither equal nor changed.
    request_settings_other_key: list[str] = field(default_factory=list)
    #: What a content policy withheld outside the model and tool calls and is not shown
    #: to be equal -> why (``diff._withheld``). Internal and experimental, as the policy.
    withheld_not_compared: dict[str, str] = field(default_factory=dict)
    #: The MCP tools both runs called, by what is known of their definitions
    #: (``diff._definitions``). Information only: no count or verdict reads it.
    tool_definitions: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    #: The skill files both runs checked (``diff._assets.compare_skill_files``).
    #: Information only, as ``tool_definitions``.
    skill_files: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    #: The same for what a run without a content policy left out at its capture level. A
    #: note only: it changes neither :attr:`is_complete` nor the exit code.
    not_recorded: dict[str, str] = field(default_factory=dict)

    @property
    def changed_count(self) -> int:
        count = len(self.env_changes)
        count += sum(1 for p in self.model_call_pairs if p.get("changed"))
        count += sum(1 for p in self.tool_call_pairs if p.get("changed"))
        count += len(self.output_changes)
        count += len(self.asset_changes)
        return count

    @property
    def added_count(self) -> int:
        count = sum(1 for p in self.model_call_pairs if p.get("added"))
        count += sum(1 for p in self.tool_call_pairs if p.get("added"))
        return count

    @property
    def removed_count(self) -> int:
        count = sum(1 for p in self.model_call_pairs if p.get("removed"))
        count += sum(1 for p in self.tool_call_pairs if p.get("removed"))
        return count

    @property
    def has_changes(self) -> bool:
        """True on ANY structural difference: changed, added or removed.

        This is the ``--assert-no-regressions`` contract ("exits 1 on any change",
        the private design/spec/diff-report-v1.md). ``changed_count`` alone excludes added and
        removed calls, so a gate on it passed when calls appeared or vanished.
        """
        return (self.changed_count + self.added_count + self.removed_count) > 0

    @property
    def differing_sections(self) -> list[dict[str, Any]]:
        """The sections that make :attr:`has_changes` true, with their counts."""

        def calls(section: str, pairs: list[dict[str, Any]]) -> dict[str, Any]:
            kinds = ("changed", "added", "removed")
            return {"section": section} | {k: sum(1 for p in pairs if p.get(k)) for k in kinds}

        def entries(section: str, changes: list[dict[str, Any]]) -> dict[str, Any]:
            return {"section": section, "changed": len(changes), "added": 0, "removed": 0}

        rows = (
            entries("environment", self.env_changes),
            calls("model_calls", self.model_call_pairs),
            calls("tool_calls", self.tool_call_pairs),
            entries("outputs", self.output_changes),
            entries("assets", self.asset_changes),
        )
        return [row for row in rows if row["changed"] or row["added"] or row["removed"]]

    @property
    def content_not_comparable_count(self) -> int:
        """Paired calls whose keyed content digests could not be compared, and each
        entry of :attr:`withheld_not_compared`.

        OTLP ingest keeps a keyed digest in place of withheld content. Digests
        under different keys (another installation), or missing, establish
        neither "same content" nor "different content", so such a pair is not
        counted as changed and the report must not say "no differences".
        """
        return sum(
            1
            for p in (*self.model_call_pairs, *self.tool_call_pairs)
            if p.get("content_not_comparable")
        ) + len(self.withheld_not_compared)

    @property
    def malformed_line_count(self) -> int:
        """Total record lines skipped as malformed, both sides, all record files."""
        return sum(
            count for files in self.skipped_malformed_lines.values() for count in files.values()
        )

    @property
    def approximate_without_changes(self) -> bool:
        """True when the alignment is approximate and nothing is listed as different.

        A pairing that may not be the exact one cannot establish that two runs
        agree: another pairing could list an added or removed call.
        """
        return bool(self.approximate_alignment) and not self.has_changes

    @property
    def is_complete(self) -> bool:
        """False exactly when the comparison establishes no verdict.

        ``--assert-no-regressions`` then exits 2, "cannot compare" (ADR-0303),
        and the report carries ``complete: false``. This is the one place the
        rule is held:

        * a record line was skipped as malformed, whatever else is listed: the
          skipped line can be the very record that pairs with an "added" or
          "removed" entry on the other side (Amendment 1);
        * nothing is listed, and either the alignment is approximate
          (:attr:`approximate_without_changes`), a capture did not finish or
          lost a call, or some paired content could not be compared, so "no
          change found" does not mean "no change".

        With a change listed and no line skipped, the verdict "the runs differ"
        stands.
        """
        if self.malformed_line_count or self.approximate_without_changes:
            return False
        return self.has_changes or not (
            self.content_not_comparable_count
            or self.assets_not_comparable
            or self.incomplete_captures
            or self.records_not_captured
        )

    def as_dict(self) -> dict[str, Any]:
        document: dict[str, Any] = {
            "run_a_id": self.run_a_id,
            "run_b_id": self.run_b_id,
            "summary": {
                "changed": self.changed_count,
                "added": self.added_count,
                "removed": self.removed_count,
            },
            # The gate's own verdict (ADR-0303): a consumer of the JSON reads the
            # property --assert-no-regressions uses instead of re-deriving it.
            "has_changes": self.has_changes,
            # Additive: whether that verdict is conclusive (is_complete).
            "complete": self.is_complete,
            # Additive (issue #74): where the call streams first diverge; null
            # when they do not (other sections may still differ).
            "first_divergence": self.first_divergence,
            # Additive: paired calls whose keyed content digests were not
            # comparable (another installation's key, or no digest).
            "content_not_comparable": self.content_not_comparable_count,
            # Always present, zeros included: absent would not distinguish "none
            # skipped" from "an older nova that skipped silently" (ADR-0303 Am. 1).
            "skipped_malformed_lines": {
                side: dict(files) for side, files in self.skipped_malformed_lines.items()
            },
            "sections": {
                "environment": {"changes": self.env_changes},
                "model_calls": {
                    "aligned": len([
                        p for p in self.model_call_pairs
                        if not p.get("added") and not p.get("removed")
                    ]),
                    "changed": sum(1 for p in self.model_call_pairs if p.get("changed")),
                    "added": sum(1 for p in self.model_call_pairs if p.get("added")),
                    "removed": sum(1 for p in self.model_call_pairs if p.get("removed")),
                    "pairs": self.model_call_pairs,
                },
                "tool_calls": {
                    "aligned": len([
                        p for p in self.tool_call_pairs
                        if not p.get("added") and not p.get("removed")
                    ]),
                    "changed": sum(1 for p in self.tool_call_pairs if p.get("changed")),
                    "added": sum(1 for p in self.tool_call_pairs if p.get("added")),
                    "removed": sum(1 for p in self.tool_call_pairs if p.get("removed")),
                    "pairs": self.tool_call_pairs,
                },
                "outputs": {"changes": self.output_changes},
            },
        }
        # Additive, and only when it applies: an older nova never approximated,
        # so an absent key means the alignment is exact.
        if self.approximate_alignment:
            document["approximate_alignment"] = list(self.approximate_alignment)
        if self.asset_changes:
            document["sections"]["assets"] = {"changes": self.asset_changes}
        if self.assets_not_comparable:
            document["assets_not_comparable"] = list(self.assets_not_comparable)
        if self.incomplete_captures:
            document["incomplete_captures"] = list(self.incomplete_captures)
        if self.records_not_captured:
            document["records_not_captured"] = {
                side: dict(counts) for side, counts in self.records_not_captured.items()
            }
        if self.withheld_not_compared:
            document["withheld_not_compared"] = dict(self.withheld_not_compared)
        if self.tool_definitions:
            document["tool_definitions"] = dict(self.tool_definitions)
        if self.skill_files:
            document["skill_files"] = dict(self.skill_files)
        if self.not_recorded:
            document["not_recorded"] = dict(self.not_recorded)
        if self.request_settings_not_compared:
            document["request_settings_not_compared"] = list(self.request_settings_not_compared)
        if self.request_settings_other_key:
            document["request_settings_other_key"] = list(self.request_settings_other_key)
        return document

    def write(self, output_path: Path) -> None:
        from novafabric.capsule._manifest_write import check_export_target  # noqa: PLC0415

        check_export_target(output_path)
        output_path.write_text(json.dumps(self.as_dict(), indent=2))
