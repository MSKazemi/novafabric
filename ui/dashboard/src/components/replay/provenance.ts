/**
 * Outcome provenance of a recorded replay (issue #269, second slice) — pure helpers.
 *
 * Everything here restates what `replay_result.yaml` and the replay capsule beside it
 * recorded; nothing is recomputed. The fidelity verdict is shown exactly as written
 * (`faithful`, `diverged`, `failed`, `not_compared` — docs/architecture/replay-modes.md
 * "Fidelity verdict"). A result without a verdict has none: it is never shown as
 * faithful, and a faithful verdict over a replay that served no call says so.
 */
import type { BadgeTone } from '../ui/primitives/Badge';
import type { RecordedReplay, ReplayCallProvenance } from '../../lib/api';

export interface VerdictView {
  /** The recorded verdict string, verbatim; null when the result has none. */
  label: string | null;
  tone: BadgeTone;
  meaning: string;
}

const VERDICTS: Record<string, { tone: BadgeTone; meaning: string }> = {
  faithful: {
    tone: 'success',
    meaning: 'every computed check was equal: no divergence, no live or unintercepted call.',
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

/** How to show *replay*'s verdict. No verdict, or an unknown one, is never success. */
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
  return { label: verdict, tone: known.tone, meaning: known.meaning };
}

/** Calls the replay served from the capsule, by the recorded counters (null when unreported). */
export function servedCount(replay: RecordedReplay): number | null {
  const m = replay.counts.model_calls_mocked;
  const t = replay.counts.tool_calls_mocked;
  if (typeof m !== 'number' && typeof t !== 'number') return null;
  return (typeof m === 'number' ? m : 0) + (typeof t === 'number' ? t : 0);
}

/**
 * A caveat for a `faithful` verdict over a replay that served no recorded call: the
 * verdict then rests on the outcome checks alone. The verdict itself is not changed.
 */
export function zeroCallCaveat(replay: RecordedReplay): string | null {
  if (replay.fidelity?.verdict !== 'faithful') return null;
  const served = servedCount(replay);
  const rowsServed = replay.calls_state === 'present' ? replay.calls.filter(c => c.provenance === 'served').length : null;
  const none = served === 0 || (served === null && rowsServed === 0);
  if (!none) return null;
  return 'This replay served no recorded model or tool call, so the verdict covers only the process outcome (exit code, output, file effects) — not any call.';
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
  { key: 'network_connections_live', label: 'network connection attempts observed (not blocked)' },
  { key: 'network_connections_unserved', label: 'of them past loopback' },
  { key: 'child_processes_unobserved', label: 'child processes whose network was not observed' },
];

/** `[label, value]` for every not-served counter the result reported, in order. */
export function notServedRows(replay: RecordedReplay): Array<{ key: string; label: string; value: number }> {
  return NOT_SERVED_COUNTERS.flatMap(({ key, label }) => {
    const value = replay.counts[key];
    return typeof value === 'number' ? [{ key, label, value }] : [];
  });
}

/** What a check's `equal` means: `null` is "not compared", never "equal". */
export function checkOutcome(equal: boolean | null | undefined): { text: string; tone: BadgeTone } {
  if (equal === true) return { text: 'equal', tone: 'success' };
  if (equal === false) return { text: 'differs', tone: 'danger' };
  return { text: 'not compared', tone: 'pending' };
}
