from __future__ import annotations

import json
from typing import Any

from novafabric._oneline import DEFAULT_LIMIT, PATH_LIMIT, one_line
from novafabric.capture.hooks._otel_genai import REQUEST_SETTING_NAMES
from novafabric.diff._first_divergence import format_first_divergence
from novafabric.diff._report import DiffReport
from novafabric.diff._withheld import NOT_RECORDED

#: Record file each ``skipped_malformed_lines`` key counts lines of.
RECORD_FILES = {
    "model_calls": "model-calls.jsonl",
    "tool_calls": "tool-calls.jsonl",
    "assets": "assets.jsonl",
}

#: Names in the line on what is not known; the JSON has them all.
_MAX_LISTED_NAMES = 10

#: Verdict line when nothing differs but record lines were skipped: "no
#: differences" is then not established, only "none among what parsed".
NO_DIFF_INCOMPLETE = (
    "No differences found in the records that parsed; the comparison is incomplete."
)


def content_not_comparable_messages(report: DiffReport) -> list[str]:
    """One sentence per paired call whose keyed content digests were not compared, and
    per stream or message a content policy withheld."""
    messages: list[str] = []
    for p in report.model_call_pairs:
        if p.get("content_not_comparable"):
            messages.append(
                f"model call at span {_shown(p.get('span_id', '?'))}: content not "
                f"comparable ({_shown(p['content_not_comparable'])})"
            )
    for p in report.tool_call_pairs:
        if p.get("content_not_comparable"):
            messages.append(
                f"tool call {_shown(p.get('tool_name', '?'))}: content not "
                f"comparable ({_shown(p['content_not_comparable'])})"
            )
    messages.extend(
        f"{name}: content withheld, not comparable ({reason})"
        for name, reason in report.withheld_not_compared.items()
    )
    return messages


def not_recorded_messages(report: DiffReport) -> list[str]:
    """One sentence per stream or message a run left out at its capture level, and one
    per reason request settings were not compared."""
    messages = [
        f"{name}: content not recorded, not compared ({reason})"
        if reason != NOT_RECORDED
        else f"{name}: {reason}, not compared"
        for name, reason in report.not_recorded.items()
    ]
    if names := report.request_settings_not_compared:
        messages.append(
            "request settings that a run did not record (an older capsule, a value with no "
            "JSON form such as a generator, or no digest key), not compared: "
            f"{', '.join(_shown(name) for name in names)}"
        )
    if names := report.request_settings_other_key:
        messages.append(
            "request settings digested under different content-digest keys, not compared: "
            f"{', '.join(_shown(name) for name in names)}. To compare them, capture both runs "
            "with the same $NOVAFABRIC_HOME/content-digest.key (32 bytes, mode 0600)"
        )
    return messages


def not_captured_messages(report: DiffReport) -> list[str]:
    """One sentence per side and kind of call that capture did not record."""
    run_ids = {"a": report.run_a_id, "b": report.run_b_id}
    messages: list[str] = []
    for side, counts in sorted(report.records_not_captured.items()):
        run = f"run {side.upper()} ({_shown(run_ids[side], PATH_LIMIT)})"
        if counts.get("report_unreadable"):
            messages.append(
                f"capture-health.json of {run} cannot be read, so it is not known "
                "whether calls were lost"
            )
        for key, kind in (("model_calls", "model"), ("tool_calls", "tool")):
            if count := counts.get(key):
                up_to = "up to " if counts.get(f"{key}_uncertain") else ""
                messages.append(
                    f"capture of {run} did not record {up_to}{count} {kind} call(s) "
                    "(capture-health.json), so they were not compared"
                )
    return messages


def _no_diff_verdict(report: DiffReport) -> str:
    """The verdict line when nothing differs among what was compared."""
    if report.malformed_line_count or report.approximate_without_changes:
        return NO_DIFF_INCOMPLETE
    if report.records_not_captured:
        return (
            "No differences found in what was captured; capture lost records or cannot "
            "say, so the comparison is incomplete."
        )
    if report.incomplete_captures:
        return (
            "No differences found in what was captured; a capture did not finish, "
            "so the comparison is incomplete."
        )
    count = report.content_not_comparable_count - len(report.withheld_not_compared)
    if report.withheld_not_compared:
        return (
            "No differences found in what could be compared; content was withheld from a "
            "capsule and is not comparable."
        )
    if count:
        return (
            "No differences found in what could be compared; the content of "
            f"{count} call(s) is not comparable."
        )
    if report.assets_not_comparable:
        return (
            "No differences found in what could be compared; a recorded asset version "
            "is unresolved."
        )
    definition, skill = report.tool_definitions.get("changed"), report.skill_files.get("changed")
    if definition and skill:
        return "No differences found in the runs; an MCP tool definition and a skill file differ."
    if definition:
        return "No differences found in the runs; an MCP tool definition differs."
    if skill:
        return "No differences found in the runs; a skill file differs."
    return "No differences found."


def asset_not_comparable_messages(report: DiffReport) -> list[str]:
    """One sentence per asset whose recorded versions could not be compared."""
    return [
        f"asset {_shown(name)}: version unresolved, not comparable"
        for name in report.assets_not_comparable
    ]


def tool_definition_messages(report: DiffReport) -> list[str]:
    """One sentence per MCP tool whose definition differs, and one for those not known."""
    found = report.tool_definitions
    messages = [
        f"{_shown(entry['tool_name'])} (mcp://{_shown(entry['server'])}): "
        f"{_digests(entry['before'])} → {_digests(entry['after'])}"
        for entry in found.get("changed", [])
    ]
    return messages + _not_known({str(entry["tool_name"]) for entry in found.get("not_known", [])})


def skill_file_messages(report: DiffReport) -> list[str]:
    """One sentence per skill file that differs, and one for those not known."""
    found = report.skill_files
    messages = [
        f"{_shown(_asset_name(entry))}: "
        f"{_digests(entry['before'])} ({_statuses(entry, 'a')}) → "
        f"{_digests(entry['after'])} ({_statuses(entry, 'b')})"
        for entry in found.get("changed", [])
    ]
    return messages + _not_known({
        f"{_asset_name(entry)} ({_statuses(entry, 'a')} → {_statuses(entry, 'b')})"
        for entry in found.get("not_known", [])
    })


def _statuses(entry: dict[str, Any], side: str) -> str:
    return _shown(", ".join(entry["statuses"][side]) or "not checked")


def _not_known(names: set[str]) -> list[str]:
    if not names:
        return []
    listed = ", ".join(_shown(name) for name in sorted(names)[:_MAX_LISTED_NAMES])
    more = len(names) - _MAX_LISTED_NAMES
    return [f"not known, so not compared: {listed}" + (f" and {more} more" if more > 0 else "")]


def _digests(digests: list[str]) -> str:
    return ", ".join(digest[:19] for digest in digests)


def _asset_line(change: dict[str, Any]) -> str:
    """``name: 1 → 2`` for one ``asset_changes`` entry."""
    sides = [
        ", ".join(
            f"{v['version']} ({v['content_hashes'][0][:19]})" if v["content_hashes"]
            else str(v["version"])
            for v in change[side]
        )
        or "not recorded"
        for side in ("before", "after")
    ]
    return f"{_asset_name(change)}: {sides[0]} → {sides[1]}"


def _asset_name(entry: dict[str, Any]) -> str:
    kind = entry.get("asset_type")
    return f"{kind}:{entry['asset_name']}" if kind else str(entry["asset_name"])


def malformed_line_messages(report: DiffReport) -> list[str]:
    """One sentence per record file with skipped malformed lines, A side first."""
    run_ids = {"a": _shown(report.run_a_id, PATH_LIMIT), "b": _shown(report.run_b_id, PATH_LIMIT)}
    messages: list[str] = []
    for side in ("a", "b"):
        for key, count in report.skipped_malformed_lines.get(side, {}).items():
            if count:
                messages.append(
                    f"skipped {count} malformed line(s) in {RECORD_FILES.get(key, key)} "
                    f"of run {side.upper()} ({run_ids[side]}): not UTF-8, not JSON, "
                    "or not a JSON object"
                )
    return messages


def approximate_alignment_messages(report: DiffReport) -> list[str]:
    """One sentence when a stream was too long to align exactly, else nothing."""
    if not report.approximate_alignment:
        return []
    streams = " and ".join(name.replace("_", " ") for name in report.approximate_alignment)
    return [
        f"Alignment approximate ({streams}): too long to align exactly, so which calls "
        "are paired, and the changed, added and removed counts, may differ from an "
        "exact alignment"
    ]


def _shown(value: Any, limit: int = DEFAULT_LIMIT) -> str:
    """A capsule-recorded value as it may appear in one line of the text report.

    Run ids, span ids, tool names, output paths, placeholder kinds and
    environment values come from capsule files, which the recorded run (or
    whoever edited the capsule) controls. Printed raw, a newline in one forged a
    report line (a fake ``No differences found.``) and an ESC started a terminal
    control sequence; :func:`novafabric._oneline.one_line` replaces both with
    ``?`` and caps the length, as the ``First divergence`` line already did. The
    ``json`` report carries the raw values.
    """
    return one_line(value, limit)


def _settings_note(pair: dict[str, Any]) -> str:
    """Which request settings changed: the name only, the record holds no value."""
    names = [
        name
        for param in pair.get("changed_params") or []
        if (name := str(param).removeprefix("gen_ai.request.")) in REQUEST_SETTING_NAMES
    ]
    return f" (request settings changed: {_shown(', '.join(names))})" if names else ""


def _placeholder_note(pair: dict[str, Any]) -> str:
    """`` (replay placeholder: live, not recorded)`` for a pair holding a replay
    capsule placeholder: the replay never recorded that call's content."""
    kinds = [
        _shown(pair[k]) for k in ("replay_placeholder_a", "replay_placeholder_b") if k in pair
    ]
    return f" (replay placeholder: {', '.join(kinds)}, not recorded)" if kinds else ""


def format_text(report: DiffReport) -> str:
    """Render *report* as the human-readable text ``nova diff`` prints."""
    lines: list[str] = []
    lines.append(
        f"Diff: {_shown(report.run_a_id, PATH_LIMIT)} → {_shown(report.run_b_id, PATH_LIMIT)}"
    )
    lines.append(
        f"  changed={report.changed_count}"
        f"  added={report.added_count}"
        f"  removed={report.removed_count}"
    )
    if report.has_changes:
        lines.extend(f"  {line}" for line in format_first_divergence(report.first_divergence))
    lines.extend(f"  ! {message}" for message in approximate_alignment_messages(report))
    lines.append("")

    if report.env_changes:
        lines.append("Environment:")
        for ch in report.env_changes:
            lines.append(
                f"  ~ {_shown(ch.get('field'))}: {_shown(repr(ch.get('before')), PATH_LIMIT)}"
                f" → {_shown(repr(ch.get('after')), PATH_LIMIT)}"
            )

    changed_models = [p for p in report.model_call_pairs if p.get("changed")]
    added_models = [p for p in report.model_call_pairs if p.get("added")]
    removed_models = [p for p in report.model_call_pairs if p.get("removed")]
    if changed_models or added_models or removed_models:
        lines.append("Model calls:")
        for p in changed_models:
            lines.append(
                f"  ~ call at span {_shown(p.get('span_id', '?'))}"
                f"{_placeholder_note(p)}{_settings_note(p)}"
            )
        for p in added_models:
            lines.append(
                f"  + call at span {_shown(p.get('span_id', '?'))} (added){_placeholder_note(p)}"
            )
        for p in removed_models:
            lines.append(
                f"  - call at span {_shown(p.get('span_id', '?'))} (removed)"
                f"{_placeholder_note(p)}"
            )

    changed_tools = [p for p in report.tool_call_pairs if p.get("changed")]
    added_tools = [p for p in report.tool_call_pairs if p.get("added")]
    removed_tools = [p for p in report.tool_call_pairs if p.get("removed")]
    if changed_tools or added_tools or removed_tools:
        lines.append("Tool calls:")
        for p in changed_tools:
            lines.append(f"  ~ {_shown(p.get('tool_name', '?'))}{_placeholder_note(p)}")
        for p in added_tools:
            lines.append(f"  + {_shown(p.get('tool_name', '?'))} (added){_placeholder_note(p)}")
        for p in removed_tools:
            lines.append(
                f"  - {_shown(p.get('tool_name', '?'))} (removed){_placeholder_note(p)}"
            )

    if report.output_changes:
        lines.append("Outputs:")
        for ch in report.output_changes:
            lines.append(f"  ~ {_shown(ch.get('path'), PATH_LIMIT)}")

    if report.asset_changes:
        lines.append("Recorded assets:")
        for ch in report.asset_changes:
            lines.append(f"  ~ {_shown(_asset_line(ch), PATH_LIMIT)}")
    if report.assets_not_comparable:
        lines.append("Assets not compared:")
        lines.extend(f"  ? {m}" for m in asset_not_comparable_messages(report))

    # DiffReport.has_changes is the one definition of "any difference" — the
    # --assert-no-regressions gate reads it too, so the two cannot disagree.
    malformed = malformed_line_messages(report)
    if malformed:
        lines.append("Skipped (not compared):")
        for message in malformed:
            lines.append(f"  ! {message}")

    not_captured = not_captured_messages(report)
    if not_captured:
        lines.append("Not captured (not compared):")
        lines.extend(f"  ! {message}" for message in not_captured)

    not_comparable = content_not_comparable_messages(report)
    if not_comparable:
        lines.append("Content not compared:")
        for message in not_comparable:
            lines.append(f"  ? {message}")
    if notes := not_recorded_messages(report):
        lines.append("Note (does not change the exit code):")
        lines.extend(f"  ? {message}" for message in notes)

    definitions = tool_definition_messages(report)
    if definitions:
        lines.append("MCP tool definitions (information, not counted):")
        lines.extend(f"  i {message}" for message in definitions)

    skills = skill_file_messages(report)
    if skills:
        lines.append("Skill files (information, not counted):")
        lines.extend(f"  i {message}" for message in skills)

    if not report.has_changes:
        lines.append(_no_diff_verdict(report))

    return "\n".join(lines)


def format_json(report: DiffReport) -> str:
    """Render *report* as indented JSON (``report.as_dict()``)."""
    return json.dumps(report.as_dict(), indent=2)


def _annotation_data(message: str) -> str:
    """Escape a workflow-command message the way ``@actions/core`` does.

    Output paths, tool names and span ids come from the workload. A newline in one
    (a legal file-name character) would end the annotation and start a second,
    attacker-chosen workflow command on the next line.
    """
    return message.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def format_github_annotations(report: DiffReport) -> str:
    """Render *report* as GitHub Actions workflow-command annotations.

    The level is ``error`` when ``report.has_changes``, else ``notice``.
    """
    # Severity follows DiffReport.has_changes, the property the gate uses. It was
    # derived from changed_count alone, so a diff whose only differences were
    # added or removed calls was annotated as a mere ``notice``.
    level = "error" if report.has_changes else "notice"
    messages: list[str] = []

    for ch in report.env_changes:
        messages.append(
            f"Environment field changed: "
            f"{ch.get('field')} {ch.get('before')!r} → {ch.get('after')!r}"
        )

    for p in report.model_call_pairs:
        span = p.get("span_id", "?")
        if p.get("changed"):
            messages.append(f"Model call changed at span {span}")
        elif p.get("added"):
            messages.append("Model call added")
        elif p.get("removed"):
            messages.append("Model call removed")

    for p in report.tool_call_pairs:
        name = p.get("tool_name", "?")
        if p.get("changed"):
            messages.append(f"Tool call changed: {name}")
        elif p.get("added"):
            messages.append(f"Tool call added: {name}")
        elif p.get("removed"):
            messages.append(f"Tool call removed: {name}")

    for ch in report.output_changes:
        messages.append(f"Output changed: {ch.get('path')}")

    for ch in report.asset_changes:
        messages.append(f"Recorded asset {ch['change']}: {_asset_line(ch)}")

    lines = [
        f"::{level} title=NovaFabric Diff::{_annotation_data(m)}" for m in messages
    ]
    # A skipped record is not a difference, so it does not raise the level; it is
    # a warning that the verdict above covers only the records that parsed.
    lines.extend(
        f"::warning title=NovaFabric Diff::{_annotation_data(m[:1].upper() + m[1:])}"
        for m in malformed_line_messages(report)
    )
    lines.extend(
        f"::warning title=NovaFabric Diff::{_annotation_data(m[:1].upper() + m[1:])}"
        for m in (*not_captured_messages(report), *content_not_comparable_messages(report))
    )
    lines.extend(
        f"::warning title=NovaFabric Diff::{_annotation_data(m)}"
        for m in asset_not_comparable_messages(report)
    )
    lines.extend(
        f"::warning title=NovaFabric Diff::{_annotation_data(m)}"
        for m in approximate_alignment_messages(report)
    )
    # Information: a notice, whatever the level of the differences.
    lines.extend(
        f"::notice title=NovaFabric Diff::{_annotation_data(f'MCP tool definition: {m}')}"
        for m in tool_definition_messages(report)
    )
    lines.extend(
        f"::notice title=NovaFabric Diff::{_annotation_data(f'Skill file: {m}')}"
        for m in skill_file_messages(report)
    )
    lines.extend(
        f"::notice title=NovaFabric Diff::{_annotation_data(m)}"
        for m in not_recorded_messages(report)
    )

    if not report.has_changes:
        lines.append(f"::notice title=NovaFabric Diff::{_no_diff_verdict(report)}")

    return "\n".join(lines)
