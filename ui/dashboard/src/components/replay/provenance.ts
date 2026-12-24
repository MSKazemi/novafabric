/**
 * Outcome provenance of a recorded replay (issue #269, second slice) — pure helpers.
 *
 * Everything here restates what `replay_result.yaml` and the replay capsule beside it
 * recorded; nothing is recomputed. The fidelity verdict is shown as written
 * (`faithful`, `diverged`, `failed`, `not_compared` — docs/architecture/replay-modes.md
 * "Fidelity verdict"), with one exception: `faithful` without every required
 * comparison is shown as `not_compared`. A result without a verdict has none: it is
 * never shown as faithful. A faithful verdict is shown as a full pass only when the result also says
 * calls were served and reports nothing not served or not observed; otherwise it keeps
 * its label and gets a caveat naming what the result reports beside it.
 *
 * The response is read defensively: an older or partial server may omit `counts`,
 * `calls` or a check list, and that must read as "not recorded", never crash.
 */
import type { BadgeTone } from '../ui/primitives/Badge';
import type { RecordedReplay, ReplayCallProvenance } from '../../lib/api';
import { parseEventParam } from '../../lib/investigationContext';

export interface VerdictView {
  /** The recorded verdict string, verbatim; null when the result has none. */
  label: string | null;
  tone: BadgeTone;
  meaning: string;
}

const VERDICTS: Record<string, { tone: BadgeTone; meaning: string }> = {
  faithful: {
    tone: 'success',
    meaning:
      'no check that decides the verdict differs and every required comparison was made (the checks are listed below): exit code, output, every recorded file effect or a complete record listing none, an observed replayed program, and that something beyond the exit code was compared. It does not show that nothing reached the network: replay observes only IPv4/IPv6 connect() calls on Python sockets.',
  },
  diverged: {
    tone: 'danger',
    meaning: 'a computed check was unequal (the failing checks are listed below).',
  },
  failed: {
    tone: 'danger',
    meaning:
      'the replayed command did not run to completion (refused before it ran, timed out, not launched, or the replay dispatcher was not installed).',
  },
  not_compared: {
    tone: 'pending',
    meaning:
      'a required check (exit code, normalised stdout, file effects, observation of the replayed program, something beyond the exit code to compare) could not be computed, the network observation coverage was not complete, or a tool the capsule holds no result for ran live or may have, so the outcome was not judged.',
  },
};

/** The checks `faithful` needs; mirrors `REQUIRED_CHECKS` in replay/_fidelity.py. */
const REQUIRED_CHECKS = [
  'exit_code', 'stdout_normalized_sha256', 'file_effects', 'observation', 'outcome_evidence',
] as const;

/**
 * The required comparisons a result file saying `faithful` does not record as made:
 * no passing check, or recorded files left uncompared (an earlier release wrote such
 * results). Empty for any other verdict.
 */
export function missingComparisons(replay: RecordedReplay): string[] {
  if (replay.fidelity?.verdict !== 'faithful') return [];
  const checks: unknown = replay.fidelity.checks;
  const listed = Array.isArray(checks) ? checks : [];
  return REQUIRED_CHECKS.filter(
    name => !listed.some(c => c?.name === name && c.equal === true && !c.uncompared_files),
  );
}

/** The recorded counters, or an empty map when the response carries none. */
export function countsOf(replay: RecordedReplay): Record<string, number | null> {
  const c = (replay as { counts?: unknown }).counts;
  return c && typeof c === 'object' ? (c as Record<string, number | null>) : {};
}

/** The per-call rows, or an empty list when the response carries none. */
export function callsOf(replay: RecordedReplay): ReplayCallProvenance[] {
  const c = (replay as { calls?: unknown }).calls;
  return Array.isArray(c) ? (c as ReplayCallProvenance[]) : [];
}

/**
 * How to show *replay*'s verdict. No verdict, or an unknown one, is never success. A
 * result file saying faithful without every required comparison is shown as
 * not_compared, and a faithful verdict with any caveat (see {@link faithfulCaveats})
 * is not shown as a pass.
 */
export function verdictView(replay: RecordedReplay): VerdictView {
  const verdict = replay.fidelity?.verdict;
  if (typeof verdict !== 'string' || verdict === '') {
    return {
      label: null,
      tone: 'neutral',
      meaning:
        replay.mode === 'mocked'
          ? 'This result records no fidelity verdict (written before the verdict existed). The outcome was not judged.'
          : `No fidelity verdict: only mocked replays compare the outcome with the recorded run; this is a ${replay.mode ?? 'replay'} result.`,
    };
  }
  const known = VERDICTS[verdict];
  if (!known) {
    return { label: verdict, tone: 'neutral', meaning: 'Unrecognised verdict, shown as recorded.' };
  }
  const missing = missingComparisons(replay);
  if (missing.length > 0) {
    return {
      label: 'not_compared',
      tone: 'pending',
      meaning: `the result file says faithful, written under an earlier rule, but it does not record these required comparisons as made: ${missing.join(', ')}. Replay again for a verdict under the current rule.`,
    };
  }
  const tone = verdict === 'faithful' && faithfulCaveats(replay).length > 0 ? 'pending' : known.tone;
  return { label: verdict, tone, meaning: known.meaning };
}

/** Calls the replay served from the capsule, by the recorded counters (null when unreported). */
export function servedCount(replay: RecordedReplay): number | null {
  const counts = countsOf(replay);
  const m = counts.model_calls_mocked;
  const t = counts.tool_calls_mocked;
  if (typeof m !== 'number' && typeof t !== 'number') return null;
  return (typeof m === 'number' ? m : 0) + (typeof t === 'number' ? t : 0);
}

/**
 * The recorded network observation coverage beside a `faithful` verdict when it is not
 * `complete`, with the gaps it names; null otherwise. A current replay never writes that
 * pair: the result dates from before the coverage decided the verdict.
 */
export function incompleteCoverage(replay: RecordedReplay): string | null {
  if (replay.fidelity?.verdict !== 'faithful') return null;
  const coverage: unknown = replay.network_observation_coverage;
  if (typeof coverage !== 'string' || coverage === '' || coverage === 'complete') return null;
  const gaps: unknown = replay.network_observation_gaps;
  const named = Array.isArray(gaps) && gaps.length > 0 ? ` (${gaps.map(String).join(', ')})` : '';
  return `${coverage}${named}`;
}

/**
 * Caveats for a `faithful` verdict, each a sentence; empty for any other verdict. The
 * verdict itself is never changed: these say what the result records beside it.
 *
 * - the result does not record how many calls were served (no counters, no call rows);
 * - it records that none was served (the verdict then rests on the outcome checks);
 * - it records calls not served or not observed (named, with their counts);
 * - it records no `observation` check: it does not show that the replayed program was
 *   observed at all (a result written by an earlier release, for one);
 * - its network observation coverage was not complete, so a live call may be missing from
 *   the counts;
 * - it lists a comparison in `unchecked`: the verdict does not cover it;
 * - it counts recorded files holding content that were not compared.
 */
export function faithfulCaveats(replay: RecordedReplay): string[] {
  if (replay.fidelity?.verdict !== 'faithful') return [];
  const caveats: string[] = [];
  const served = servedCount(replay);
  const rowsServed = replay.calls_state === 'present'
    ? callsOf(replay).filter(c => c.provenance === 'served').length
    : null;
  if (served === null && rowsServed === null) {
    caveats.push('Served count not recorded: this result does not say whether any recorded call was served, so the verdict cannot be read as covering any call.');
  } else if (served === 0 || (served === null && rowsServed === 0)) {
    const outcome = uncheckedOf(replay).includes('file_effects') ? 'exit code, output' : 'exit code, output, file effects';
    caveats.push(`This replay served no recorded model or tool call, so the verdict covers only the process outcome (${outcome}) — not any call.`);
  }
  const nonZero = notServedRows(replay).filter(r => r.value > 0);
  if (nonZero.length > 0) {
    const named = nonZero.map(r => `${r.value} ${r.label}`).join('; ');
    caveats.push(`The result also records calls not served or not observed (${named}). The verdict is shown as recorded; read these counts before relying on it.`);
  }
  const checks: unknown = replay.fidelity.checks;
  if (!Array.isArray(checks) || !checks.some(c => c?.name === 'observation' && c.equal === true)) {
    caveats.push('This result does not record that the replayed program was observed (no passing observation check, as in results written by an earlier release), so its verdict may rest only on no live call having been counted.');
  }
  const coverage = incompleteCoverage(replay);
  if (coverage !== null) {
    caveats.push(`Network observation coverage was ${coverage}: a live call may have been made without being counted. This verdict was recorded under an earlier rule; a replay now reads not_compared when that happens.`);
  }
  const unchecked = uncheckedOf(replay);
  if (unchecked.length > 0) {
    caveats.push(`Not compared: ${unchecked.join(', ')}. The result holds nothing to compare for it, so the verdict does not cover it.`);
  }
  const files = uncomparedFiles(replay);
  if (files > 0) {
    caveats.push(`Not compared: ${files} recorded file(s) holding content. The replay did not write them again, so the verdict does not cover them.`);
  }
  return caveats;
}

/** Recorded files holding content that a check says it did not compare. */
export function uncomparedFiles(replay: RecordedReplay): number {
  const checks: unknown = replay.fidelity?.checks;
  if (!Array.isArray(checks)) return 0;
  return checks.reduce((n: number, c) => n + (typeof c?.uncompared_files === 'number' ? c.uncompared_files : 0), 0);
}

/** The comparisons the result lists in `fidelity.unchecked`; empty when it lists none. */
export function uncheckedOf(replay: RecordedReplay): string[] {
  const names: unknown = replay.fidelity?.unchecked;
  return Array.isArray(names) ? names.map(String) : [];
}

/**
 * Whether the comparison of the run and *replay* can be opened, and why not. Only the
 * server knows where a replay capsule is and whether it may read it, so an answer without
 * `comparison` (an older server) or with a state this dashboard does not know gives no link.
 */
export function comparisonView(replay: RecordedReplay): { openable: boolean; reason: string | null } {
  const comparison: unknown = replay.comparison;
  const { state, reason } = (comparison && typeof comparison === 'object' ? comparison : {}) as {
    state?: unknown; reason?: unknown;
  };
  if (state === 'available') return { openable: true, reason: null };
  if (typeof reason === 'string' && reason !== '') return { openable: false, reason };
  return { openable: false, reason: 'this server does not say whether it can open one' };
}

export interface ProvenanceLabel {
  text: string;
  tone: BadgeTone;
  detail: string;
}

/** The label of one call's provenance. `unknown` shows the placeholder verbatim. */
export function provenanceLabel(call: ReplayCallProvenance): ProvenanceLabel {
  switch (call.provenance) {
    case 'served':
      return { text: 'served from capsule', tone: 'success', detail: 'The recorded response or result was returned; nothing ran.' };
    case 'live':
      return { text: 'ran live', tone: 'danger', detail: 'Not served from the capsule: the call reached its real provider or tool.' };
    case 'refused':
      return { text: 'refused', tone: 'pending', detail: 'Stopped by the replay before it ran.' };
    case 'unmatched':
      return { text: 'not served (unmatched)', tone: 'pending', detail: 'No recorded call matched it, so nothing was served.' };
    default:
      return {
        text: `unknown: ${call.placeholder ?? '?'}`,
        tone: 'neutral',
        detail: 'A placeholder this dashboard does not know; shown as recorded.',
      };
  }
}

/** Counters of what the replay did not serve or could not observe, in reading order. */
export const NOT_SERVED_COUNTERS: ReadonlyArray<{ key: string; label: string }> = [
  { key: 'model_calls_live', label: 'model calls ran live' },
  { key: 'model_calls_blocked', label: 'model calls blocked by --hermetic' },
  { key: 'tool_calls_live', label: 'intercepted tool calls ran live' },
  { key: 'tool_calls_refused', label: 'tool calls refused' },
  { key: 'model_calls_unmatched', label: 'model calls with no recorded answer' },
  { key: 'tool_calls_unmatched', label: 'tool calls with no recorded match' },
  { key: 'model_calls_not_servable', label: 'recorded model calls on surfaces replay cannot serve' },
  { key: 'tool_calls_not_interceptable', label: 'recorded tool calls on surfaces replay does not intercept (not listed per call)' },
  { key: 'network_connections_live', label: 'connect() attempts on Python sockets, observed not blocked (not native code, Unix sockets or DNS)' },
  { key: 'network_connections_unserved', label: 'of them past loopback' },
  { key: 'child_processes_unobserved', label: 'child processes whose network was not observed' },
];

/** `[label, value]` for every not-served counter the result reported, in order. */
export function notServedRows(replay: RecordedReplay): Array<{ key: string; label: string; value: number }> {
  return NOT_SERVED_COUNTERS.flatMap(({ key, label }) => {
    const value = countsOf(replay)[key];
    return typeof value === 'number' ? [{ key, label, value }] : [];
  });
}

/** What a check's `equal` means: `null` is "not compared", never "equal". */
export function checkOutcome(equal: boolean | null | undefined): { text: string; tone: BadgeTone } {
  if (equal === true) return { text: 'equal', tone: 'success' };
  if (equal === false) return { text: 'differs', tone: 'danger' };
  return { text: 'not compared', tone: 'pending' };
}

/**
 * The `?event=` key of the source run's recorded event a call row was served from, or
 * null when there is none to link to.
 *
 * A mocked replay capsule holds each served (or covered) call as the recorded record
 * itself, so a `served` row's `call_id` is the source run's `model_call_id` /
 * `tool_call_id`, and the Run Explorer keys that event `<stream>:<record id>`. A `live`,
 * `refused` or `unmatched` row is a placeholder whose ID the replay minted: it names no
 * recorded event, so it gets no link — a link would point at a call the run never
 * recorded. A served row without an ID, or with one a link cannot carry, gets none either.
 */
export function recordedEventKey(call: ReplayCallProvenance): string | null {
  if (call.provenance !== 'served') return null;
  if (call.stream !== 'model' && call.stream !== 'tool') return null;
  if (typeof call.call_id !== 'string' || call.call_id === '') return null;
  return parseEventParam(`${call.stream}:${call.call_id}`);
}
