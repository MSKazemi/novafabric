/**
 * Aligned A/B comparison of two runs' model and tool calls (issue #270, first slice).
 *
 * Pure read of the `GET /api/diff` response: every verdict here is the server's
 * (`DiffEngine`, the same code `nova diff` runs). Nothing is re-diffed in the
 * browser. The pairs keep the engine's alignment order, and the first divergent
 * step is the engine's own `first_divergence` (issue #74), matched to a pair by
 * its record ids — never guessed from a position.
 *
 * Where the response cannot say something, the result says so: a missing
 * `first_divergence` key (an older server) is `not_derivable`, and record lines
 * the engine skipped as malformed make the comparison `incomplete`, so a changed
 * or partial diff is never shown as "identical". A pair whose content the engine
 * could not compare (`content_not_comparable`) is `not_compared`, not `unchanged`.
 */

import { pageOf } from '../../lib/diffPage';
import { novaCommand, pathWord } from '../../lib/shell';

export type StreamKey = 'model_calls' | 'tool_calls';
export type Verdict = 'changed' | 'added' | 'removed' | 'unchanged' | 'not_compared';

export interface AlignedRow {
  /** Stable DOM-safe key: `<stream>-<position>`. */
  key: string;
  stream: StreamKey;
  /** 0-based position of the pair in the engine's alignment for this stream. */
  position: number;
  verdict: Verdict;
  /** What differs, in the engine's words (`request`, `response`, `arguments`, …). */
  aspects: string[];
  /** Sampling parameters that changed (model calls only). */
  changedParams: string[];
  /**
   * Why the engine could not compare this pair's content, else null. Set beside
   * `changed` too: something else differs and the content is still unknown.
   */
  notCompared: string | null;
  idA: string | null;
  idB: string | null;
  /** Tool name for tool calls; null for model calls (the server sends none). */
  toolName: string | null;
  statusA: string | null;
  statusB: string | null;
  /** `replay_placeholder_a/_b`: the record is a replay placeholder of this kind. */
  placeholderA: string | null;
  placeholderB: string | null;
  isFirstDivergence: boolean;
}

export interface FirstDivergenceDetail {
  /** Step index counted from 0, as `nova diff` prints it. */
  index: number;
  indexA: number | null;
  indexB: number | null;
  stream: StreamKey;
  eventType: string;
  reason: 'changed' | 'added' | 'removed';
  aspects: string[];
  recordIdA: string | null;
  recordIdB: string | null;
  /** `started_at`: model and tool calls merged by time; `per_stream`: one stream only. */
  timeline: 'started_at' | 'per_stream';
}

export type FirstDivergence =
  | {
      kind: 'found';
      detail: FirstDivergenceDetail;
      rowKey: string | null;
      /** Set when no loaded pair matches and more pairs of its stream are not loaded. */
      notLoaded?: true;
    }
  | { kind: 'none' }
  | { kind: 'not_derivable'; why: string };

/** One stream of a comparison of which only the first pairs are loaded; counts are the server's. */
export interface StreamPart {
  loaded: number;
  total: number;
  changed: number;
  added: number;
  removed: number;
  /** How many of the changed, added and removed pairs are not loaded. */
  differencesNotLoaded: number;
}
export type ComparisonPart = Record<StreamKey, StreamPart>;

export interface AlignedComparison {
  /** The ids the comparison was requested with (what `nova diff` takes). */
  runA: string;
  runB: string;
  rows: Record<StreamKey, AlignedRow[]>;
  firstDivergence: FirstDivergence;
  /** The server's gate verdict (`has_changes`); null when the response has none. */
  hasChanges: boolean;
  /** Record lines the engine skipped as malformed, both runs, both files. */
  skippedLines: number;
  environmentChanges: number;
  outputChanges: number;
  /**
   * Streams the engine could not align exactly (`approximate_alignment`): which
   * calls are paired there, and the counts, may differ from an exact alignment.
   */
  approximateStreams: StreamKey[];
  /** The server said `complete: false`: its verdict is not conclusive, whatever the reason. */
  serverIncomplete: boolean;
  /**
   * Listed differences: changed, added and removed calls plus environment and
   * output changes — the sum `nova diff` prints as `changed= added= removed=`.
   */
  differenceCount: number;
  /** Set when `rows` holds only the first pairs of a stream; null when it holds all. */
  part: ComparisonPart | null;
  /** Calls whose content was not compared, in the whole comparison, loaded or not. */
  notComparedCount: number;
  /** One sentence per side and kind of call that capture did not record. */
  notCaptured: string[];
  /** Which request settings were not compared, and why. A note: the verdict stands. */
  requestSettings: string[];
}

type Obj = Record<string, unknown>;

const asObj = (v: unknown): Obj => (v && typeof v === 'object' && !Array.isArray(v) ? (v as Obj) : {});
const asStr = (v: unknown): string | null => (typeof v === 'string' ? v : null);
const asInt = (v: unknown): number | null => (typeof v === 'number' && Number.isInteger(v) ? v : null);
const asList = (v: unknown): unknown[] => (Array.isArray(v) ? v : []);

/** Report flag -> aspect name, per stream, in the engine's order (`_first_divergence._ASPECTS`). */
const ASPECTS: Record<StreamKey, Array<[string, string]>> = {
  model_calls: [
    ['request_changed', 'request'],
    ['response_changed', 'response'],
    ['provider_changed', 'provider'],
    ['params_changed', 'params'],
    ['status_changed', 'status'],
    ['content_changed', 'content'],
  ],
  tool_calls: [
    ['arguments_changed', 'arguments'],
    ['result_changed', 'result'],
    ['status_changed', 'status'],
    ['content_changed', 'content'],
  ],
};

const ID_KEYS: Record<StreamKey, [string, string]> = {
  model_calls: ['model_call_id_a', 'model_call_id_b'],
  tool_calls: ['tool_call_id_a', 'tool_call_id_b'],
};

function verdictOf(pair: Obj): Verdict {
  // Same precedence as the engine's `_reason`.
  if (pair.added === true) return 'added';
  if (pair.removed === true) return 'removed';
  if (pair.changed === true) return 'changed';
  // Nothing was found to differ, but the content was not looked at either.
  if (typeof pair.content_not_comparable === 'string') return 'not_compared';
  return 'unchanged';
}

/** True for a changed, added or removed pair: what the server found to differ. */
export function isDifference(row: AlignedRow): boolean {
  return row.verdict === 'changed' || row.verdict === 'added' || row.verdict === 'removed';
}

function buildRows(stream: StreamKey, raw: unknown): AlignedRow[] {
  const [idKeyA, idKeyB] = ID_KEYS[stream];
  return asList(raw).map((item, position) => {
    const pair = asObj(item);
    const verdict = verdictOf(pair);
    return {
      key: `${stream}-${position}`,
      stream,
      position,
      verdict,
      aspects: verdict === 'changed' ? ASPECTS[stream].filter(([flag]) => pair[flag] === true).map(([, name]) => name) : [],
      changedParams: asList(pair.changed_params).filter((p): p is string => typeof p === 'string'),
      notCompared: asStr(pair.content_not_comparable),
      idA: asStr(pair[idKeyA]),
      idB: asStr(pair[idKeyB]),
      toolName: stream === 'tool_calls' ? asStr(pair.tool_name) : null,
      statusA: asStr(pair.status_a),
      statusB: asStr(pair.status_b),
      placeholderA: asStr(pair.replay_placeholder_a),
      placeholderB: asStr(pair.replay_placeholder_b),
      isFirstDivergence: false,
    };
  });
}

/** What part of the pairs an answer holds, or null when it holds them all. */
function partOf(raw: unknown, sections: Obj, rows: Record<StreamKey, AlignedRow[]>): ComparisonPart | null {
  const totals = pageOf(raw)?.totals;
  if (!totals) return null;
  const of = (stream: StreamKey): StreamPart => {
    const counts = asObj(sections[stream]);
    const loaded = rows[stream].length;
    const count = (verdict: 'changed' | 'added' | 'removed') =>
      asInt(counts[verdict]) ?? rows[stream].filter(r => r.verdict === verdict).length;
    const [changed, added, removed] = [count('changed'), count('added'), count('removed')];
    return {
      loaded, total: Math.max(loaded, asInt(totals[stream]) ?? loaded), changed, added, removed,
      differencesNotLoaded: Math.max(0, changed + added + removed - rows[stream].filter(isDifference).length),
    };
  };
  const part = { model_calls: of('model_calls'), tool_calls: of('tool_calls') };
  return isPart(part.model_calls) || isPart(part.tool_calls) ? part : null;
}

/** True when pairs of the stream are not loaded. */
export function isPart(stream: StreamPart): boolean {
  return stream.loaded < stream.total;
}

/** "First 2,000 of 10,000 model calls and first 2,000 of 8,000 tool calls": the streams loaded in part. */
export function describePart(part: ComparisonPart): string {
  const text = ([['model_calls', 'model calls'], ['tool_calls', 'tool calls']] as const)
    .filter(([stream]) => isPart(part[stream]))
    .map(([stream, name]) => `first ${part[stream].loaded.toLocaleString('en-US')} of ${part[stream].total.toLocaleString('en-US')} ${name}`)
    .join(' and ');
  return text.charAt(0).toUpperCase() + text.slice(1);
}

/** Changed, added and removed calls that are on pages not loaded. */
export function differencesNotLoaded(c: AlignedComparison): number {
  return c.part ? c.part.model_calls.differencesNotLoaded + c.part.tool_calls.differencesNotLoaded : 0;
}

function parseDivergence(raw: unknown): FirstDivergenceDetail | null {
  const d = asObj(raw);
  const stream = d.stream;
  const reason = d.reason;
  const index = asInt(d.index);
  if ((stream !== 'model_calls' && stream !== 'tool_calls') || index === null) return null;
  if (reason !== 'changed' && reason !== 'added' && reason !== 'removed') return null;
  return {
    index,
    indexA: asInt(d.index_a),
    indexB: asInt(d.index_b),
    stream,
    eventType: asStr(d.event_type) ?? (stream === 'model_calls' ? 'model_call' : 'tool_call'),
    reason,
    aspects: asList(d.aspects).filter((a): a is string => typeof a === 'string'),
    recordIdA: asStr(d.record_id_a),
    recordIdB: asStr(d.record_id_b),
    timeline: d.timeline === 'started_at' ? 'started_at' : 'per_stream',
  };
}

/**
 * The one pair the divergence names: same stream, same verdict, same record id on
 * each side. With no record ids, or with ids shared by several pairs, the pair is
 * not identifiable and null is returned rather than a guess.
 */
function matchRow(rows: AlignedRow[], d: FirstDivergenceDetail): AlignedRow | null {
  if (d.recordIdA === null && d.recordIdB === null) return null;
  const hits = rows.filter(r => r.verdict === d.reason && r.idA === d.recordIdA && r.idB === d.recordIdB);
  return hits.length === 1 ? hits[0] : null;
}

/** The streams an `approximate_alignment` value names; none when it is absent. */
export function approximateStreamsOf(raw: unknown): StreamKey[] {
  return asList(raw).filter((s): s is StreamKey => s === 'model_calls' || s === 'tool_calls');
}

/** The notice for an approximate alignment, worded like `nova diff`; null when exact. */
export function approximateNotice(streams: StreamKey[]): string | null {
  if (streams.length === 0) return null;
  const names = streams.map(s => s.replace('_', ' ')).join(' and ');
  return `Alignment approximate (${names}): too long to align exactly, so which calls are paired, and the changed, added and removed counts, may differ from an exact alignment.`;
}

/**
 * `records_not_captured` in the sentences of `nova diff` (`_format.not_captured_messages`);
 * none when nothing is known lost.
 */
export function notCapturedNotices(raw: unknown, runA: string, runB: string): string[] {
  const runs: Record<string, string> = { a: runA, b: runB };
  return Object.entries(asObj(raw)).sort(([x], [y]) => x.localeCompare(y)).flatMap(([side, value]) => {
    const counts = asObj(value);
    const run = `run ${side.toUpperCase()} (${runs[side] ?? ''})`;
    const lines = counts.report_unreadable
      ? [`capture-health.json of ${run} cannot be read, so it is not known whether calls were lost.`] : [];
    for (const [key, kind] of [['model_calls', 'model'], ['tool_calls', 'tool']] as const) {
      const count = asInt(counts[key]);
      if (!count) continue;
      const upTo = counts[`${key}_uncertain`] ? 'up to ' : '';
      lines.push(`Capture of ${run} did not record ${upTo}${count} ${kind} call(s) (capture-health.json), so they were not compared.`);
    }
    return lines;
  });
}

/** `request_settings_not_compared` and `_other_key`, worded like `_format.not_recorded_messages`. */
export function requestSettingNotices(notCompared: unknown, otherKey: unknown): string[] {
  const named = (v: unknown) => asList(v).filter((n): n is string => typeof n === 'string').join(', ');
  const unrecorded = named(notCompared);
  const keyed = named(otherKey);
  return [
    ...(unrecorded ? [`Request settings that a run did not record (an older capsule, a value with no JSON form such as a generator, or no digest key), not compared: ${unrecorded}.`] : []),
    ...(keyed ? [`Request settings digested under different content-digest keys, not compared: ${keyed}. To compare them, capture both runs with the same $NOVAFABRIC_HOME/content-digest.key (32 bytes, mode 0600).`] : []),
  ];
}

function countSkipped(raw: unknown): number {
  let total = 0;
  for (const files of Object.values(asObj(raw))) {
    for (const n of Object.values(asObj(files))) {
      if (typeof n === 'number' && n > 0) total += n;
    }
  }
  return total;
}

/** Shape a `GET /api/diff` response (or a bare `nova diff --output-format json` report). */
export function buildAlignedComparison(raw: unknown, requested?: { runA?: string; runB?: string }): AlignedComparison {
  const wrapper = asObj(raw);
  // `/api/diff` nests the engine's report under `report`; the CLI's JSON is flat.
  const report = 'report' in wrapper ? asObj(wrapper.report) : wrapper;
  const sections = asObj(wrapper.sections ?? report.sections);

  const modelPairs = report.model_call_pairs ?? asObj(sections.model_calls).pairs;
  const toolPairs = report.tool_call_pairs ?? asObj(sections.tool_calls).pairs;
  const rows: Record<StreamKey, AlignedRow[]> = {
    model_calls: buildRows('model_calls', modelPairs),
    tool_calls: buildRows('tool_calls', toolPairs),
  };

  const environmentChanges = asList(report.env_changes ?? asObj(sections.environment).changes).length;
  const outputChanges = asList(report.output_changes ?? asObj(sections.outputs).changes).length;
  const allRows = [...rows.model_calls, ...rows.tool_calls];
  const differingRows = allRows.filter(isDifference).length;
  // Pairs that are not loaded count too: the server's counts say what is among them.
  const part = partOf(wrapper, sections, rows);
  const callDifferences = differingRows
    + (part ? part.model_calls.differencesNotLoaded + part.tool_calls.differencesNotLoaded : 0);
  const notComparedLoaded = allRows.filter(r => r.notCompared !== null).length;
  const notComparedCount = part
    ? Math.max(notComparedLoaded, asInt(wrapper.content_not_comparable) ?? 0) : notComparedLoaded;
  const uncompared = notComparedCount > 0;
  const anyRowDiffers = callDifferences > 0;
  // The server's verdict wins; without one, any listed difference counts. Never
  // "no changes" because a flag was missing.
  const serverVerdict = typeof wrapper.has_changes === 'boolean' ? wrapper.has_changes
    : typeof report.has_changes === 'boolean' ? report.has_changes : null;
  const hasChanges = serverVerdict === true || anyRowDiffers || environmentChanges > 0 || outputChanges > 0;

  const skippedLines = countSkipped(wrapper.skipped_malformed_lines ?? report.skipped_malformed_lines);

  const approximateStreams = approximateStreamsOf(wrapper.approximate_alignment ?? report.approximate_alignment);

  const serverIncomplete = (wrapper.complete ?? report.complete) === false;

  let firstDivergence: FirstDivergence;
  const fdRaw = 'first_divergence' in report ? report.first_divergence
    : 'first_divergence' in wrapper ? wrapper.first_divergence : undefined;
  if (fdRaw === undefined) {
    firstDivergence = { kind: 'not_derivable', why: 'This server does not report a first divergence; upgrade nova serve, or run the CLI command below.' };
  } else if (fdRaw === null && !anyRowDiffers && (serverIncomplete || approximateStreams.length > 0 || uncompared)) {
    firstDivergence = { kind: 'not_derivable', why: 'The comparison is partial, so finding no divergent call does not show that the calls agree.' };
  } else if (fdRaw === null) {
    firstDivergence = anyRowDiffers
      // The engine found no divergent call but lists one: contradictory input.
      ? { kind: 'not_derivable', why: 'The server reports no first divergence but lists a changed, added or removed call.' }
      : { kind: 'none' };
  } else {
    const detail = parseDivergence(fdRaw);
    if (detail === null) {
      firstDivergence = { kind: 'not_derivable', why: 'The server sent a first divergence this dashboard cannot read.' };
    } else {
      const row = matchRow(rows[detail.stream], detail);
      if (row) row.isFirstDivergence = true;
      // Without a record id no page could show which pair it is.
      const notLoaded = !row && part !== null && isPart(part[detail.stream])
        && (detail.recordIdA !== null || detail.recordIdB !== null);
      firstDivergence = { kind: 'found', detail, rowKey: row?.key ?? null, ...(notLoaded ? { notLoaded: true as const } : {}) };
    }
  }

  const runA = requested?.runA || asStr(wrapper.run_a_id) || asStr(report.run_a_id) || '';
  const runB = requested?.runB || asStr(wrapper.run_b_id) || asStr(report.run_b_id) || '';

  return {
    runA,
    runB,
    rows,
    firstDivergence,
    hasChanges,
    skippedLines,
    environmentChanges,
    outputChanges,
    approximateStreams,
    serverIncomplete,
    differenceCount: callDifferences + environmentChanges + outputChanges,
    part,
    notComparedCount,
    notCaptured: notCapturedNotices(wrapper.records_not_captured ?? report.records_not_captured, runA, runB),
    requestSettings: requestSettingNotices(
      wrapper.request_settings_not_compared ?? report.request_settings_not_compared,
      wrapper.request_settings_other_key ?? report.request_settings_other_key,
    ),
  };
}

export type ComparisonVerdictKind = 'differs' | 'no_differences' | 'partial';

/**
 * True when the verdict is not conclusive: the server said so (`complete`), or,
 * from a server without that field, record lines were skipped or the alignment
 * is approximate and listed no difference.
 */
export function isIncomplete(c: AlignedComparison): boolean {
  return c.serverIncomplete || c.skippedLines > 0
    || (!c.hasChanges && (c.approximateStreams.length > 0 || c.notComparedCount > 0));
}

/** The loaded pairs whose content the engine could not compare, in display order. */
export function notComparedRows(c: AlignedComparison): AlignedRow[] {
  return [...c.rows.model_calls, ...c.rows.tool_calls].filter(r => r.notCompared !== null);
}

/**
 * True when a pair whose content was not compared may come before the first
 * divergence: earlier in the same stream, or anywhere in the other one, which has
 * no order against it in the response.
 */
export function mayHaveDivergedEarlier(c: AlignedComparison): boolean {
  if (c.firstDivergence.kind !== 'found') return false;
  const { detail, rowKey } = c.firstDivergence;
  const at = c.rows[detail.stream].find(r => r.key === rowKey)?.position;
  // Where one that is not loaded stands is not known.
  const loaded = notComparedRows(c);
  return c.notComparedCount > loaded.length || loaded.some(r => r.verdict === 'not_compared'
    && (r.stream !== detail.stream || at === undefined || r.position < at));
}

export const EARLIER_DIVERGENCE_NOTE = 'This is the first difference the server could establish: an earlier call may differ in content it could not compare.';

/**
 * What a view says when some pairs' content was not compared; null when all was.
 * `count` is the server's, when not every pair is loaded.
 */
export function notComparedNotice(reasons: string[], count = reasons.length): string | null {
  const n = Math.max(count, reasons.length);
  if (n === 0) return null;
  const why = [...new Set(reasons), ...(n > reasons.length ? ['some of them are not loaded'] : [])].join('; ');
  return `The content of ${n} call pair${n !== 1 ? 's' : ''} could not be compared (${why}), so ${n !== 1 ? 'those calls are' : 'that call is'} not known to be the same.`;
}

/**
 * The comparison's overall verdict in words, for a compact badge (the N-run cards).
 *
 * Worded like `nova diff`: "no differences" only when the server compared every
 * record and found none — never "identical". Skipped record lines make it
 * `incomplete` whatever else the response says, because the skipped line may be
 * the very record that differs (the same rule that makes
 * `nova diff --assert-no-regressions` exit 2).
 */
export function comparisonVerdict(c: AlignedComparison): { kind: ComparisonVerdictKind; label: string } {
  const n = c.differenceCount;
  const counted = n > 0 ? `${n} difference${n !== 1 ? 's' : ''}` : 'differs';
  const qualifiers = [
    ...(c.approximateStreams.length > 0 ? ['approximate'] : []),
    ...(c.notComparedCount > 0 ? ['content not compared'] : []),
  ];
  const differences = [counted, ...qualifiers].join(' · ');
  if (isIncomplete(c)) {
    const nothing = ['partial', ...qualifiers].join(' · ');
    return { kind: 'partial', label: c.hasChanges ? `${differences} · partial` : nothing };
  }
  return c.hasChanges ? { kind: 'differs', label: differences } : { kind: 'no_differences', label: 'no differences' };
}

/**
 * Keys of the rows that differ (changed, added or removed), in the order the view
 * lists them: model calls, then tool calls, each in the engine's alignment order.
 * This is display order for stepping through differences — the time-ordered
 * earliest one is `firstDivergence`, which the engine computes.
 */
export function differenceKeys(c: AlignedComparison): string[] {
  return [...c.rows.model_calls, ...c.rows.tool_calls].filter(isDifference).map(r => r.key);
}

/**
 * What names a compared run in a `nova diff` command: its id, or for a replay the path of
 * its capsule, since `nova diff` looks an id up among captured runs only.
 */
export function cliRef(runId: string, records: unknown): string {
  const { manifest, capsule_path: path } = (records ?? {}) as {
    manifest?: Record<string, unknown> | null; capsule_path?: unknown;
  };
  return manifest?.replay_of_run_id && typeof path === 'string' && path !== '' ? path : runId;
}

/**
 * The equivalent CLI invocation. `nova diff` takes a run id or a capsule path for
 * each side (`cli/_capsule_ref.py`) and prints the same first divergence in its
 * text output; `--output-format json` gives the report this view reads.
 */
export function diffCliCommand(runA: string, runB: string, opts: { json?: boolean } = {}): string {
  return novaCommand('nova diff', {
    args: [pathWord(runA, 'run-a'), pathWord(runB, 'run-b')],
    options: [opts.json && ['--output-format', 'json']],
  });
}

const VERDICT_WORDS: Record<Verdict, string> = {
  changed: 'Changed',
  added: 'Added in B',
  removed: 'Removed in B',
  unchanged: 'Unchanged',
  not_compared: 'Content not compared',
};

/** The verdict in words — the view never relies on colour alone. */
export function verdictLabel(verdict: Verdict): string {
  return VERDICT_WORDS[verdict];
}

/** "what differs" for one row, in words. */
export function describeRow(row: AlignedRow): string {
  if (row.verdict === 'added') return 'only in run B';
  if (row.verdict === 'removed') return 'only in run A';
  if (row.verdict === 'unchanged') return '—';
  const unknown = row.notCompared !== null ? `content not compared: ${row.notCompared}` : null;
  if (row.verdict === 'not_compared') return unknown ?? '—';
  const parts = row.aspects.map(a => {
    if (a === 'params' && row.changedParams.length > 0) return `params (${row.changedParams.join(', ')})`;
    // The engine also compares the error type, so equal statuses can differ.
    if (a === 'status' && row.statusA !== null && row.statusA === row.statusB) return `status ${row.statusA} (error type changed)`;
    if (a === 'status' && (row.statusA !== null || row.statusB !== null)) return `status ${row.statusA ?? '—'} → ${row.statusB ?? '—'}`;
    return a;
  });
  if (unknown) parts.push(unknown);
  return parts.length > 0 ? parts.join(', ') : 'changed (no detail reported)';
}

/** One-line summary of the first divergence, worded like `nova diff`'s text output. */
export function describeDivergence(d: FirstDivergenceDetail): string {
  const what = d.eventType.replace('_', ' ');
  const aspects = d.aspects.length > 0 ? ` (${d.aspects.join(', ')})` : '';
  return `Step ${d.index}: ${what} ${d.reason}${aspects}`;
}

/**
 * The first divergence as one spoken sentence, for the live region when a
 * comparison loads: "First divergence is at step 3, a model call changed (request)."
 * Worded apart from `describeDivergence` so the two never read as one text.
 */
export function announceDivergence(d: FirstDivergenceDetail): string {
  const aspects = d.aspects.length > 0 ? ` (${d.aspects.join(', ')})` : '';
  return `First divergence is at step ${d.index}, a ${d.eventType.replace('_', ' ')} ${d.reason}${aspects}.`;
}

/** How the step index was counted, so a per-stream position is never read as a time order. */
export function describeTimeline(d: FirstDivergenceDetail): string {
  return d.timeline === 'started_at'
    ? 'Steps count model and tool calls together, ordered by started_at, from 0.'
    : `Steps count ${d.stream === 'model_calls' ? 'model' : 'tool'} calls only, from 0: some call has no started_at, so no order across model and tool calls is claimed.`;
}
