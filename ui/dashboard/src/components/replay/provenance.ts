/**
 * Outcome provenance of a recorded replay (issue #269, second slice) — pure helpers.
 *
 * Everything here restates what `replay_result.yaml` and the replay capsule beside it
 * recorded; nothing is recomputed. The fidelity verdict is shown exactly as written
 * (`faithful`, `diverged`, `failed`, `not_compared` — docs/architecture/replay-modes.md
 * "Fidelity verdict"). A result without a verdict has none: it is never shown as
 * faithful. A faithful verdict is shown as a full pass only when the result also says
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
      'no check that decides the verdict was recorded as unequal or left uncompared (the checks are listed below). It does not show that nothing reached the network: replay observes only IPv4/IPv6 connect() calls on Python sockets.',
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
      'a required check (exit code, normalised stdout, file effects) could not be computed, so the outcome was not judged.',
  },
};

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
 * How to show *replay*'s verdict. No verdict, or an unknown one, is never success, and
 * a faithful verdict with any caveat (see {@link faithfulCaveats}) is not shown as a pass.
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
 * Caveats for a `faithful` verdict, each a sentence; empty for any other verdict. The
 * verdict itself is never changed: these say what the result records beside it.
 *
 * - the result does not record how many calls were served (no counters, no call rows);
 * - it records that none was served (the verdict then rests on the outcome checks);
 * - it records calls not served or not observed (named, with their counts).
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
    caveats.push('This replay served no recorded model or tool call, so the verdict covers only the process outcome (exit code, output, file effects) — not any call.');
  }
  const nonZero = notServedRows(replay).filter(r => r.value > 0);
  if (nonZero.length > 0) {
    const named = nonZero.map(r => `${r.value} ${r.label}`).join('; ');
    caveats.push(`The result also records calls not served or not observed (${named}). The verdict is shown as recorded; read these counts before relying on it.`);
  }
  return caveats;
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
  { key: 'tool_calls_live', label: 'intercepted tool calls ran live' },
  { key: 'tool_calls_refused', label: 'tool calls refused' },
  { key: 'model_calls_unmatched', label: 'model calls with no recorded answer' },
  { key: 'tool_calls_unmatched', label: 'tool calls with no recorded match' },
  { key: 'model_calls_not_servable', label: 'recorded model calls on surfaces replay cannot serve' },
  { key: 'tool_calls_not_interceptable', label: 'recorded tool calls on surfaces replay does not intercept (not listed per call)' },
  { key: 'network_connections_live', label: 'connect() attempts on Python sockets, observed not blocked (not native code, Unix sockets, unconnected UDP, direct _socket use or DNS)' },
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
