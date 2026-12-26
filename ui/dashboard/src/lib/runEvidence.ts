/**
 * What the checks of one run add up to. Pure. The rule everything here keeps: a check that did
 * not run, or whose answer says nothing, never reads as passed, and what capture says about
 * itself is a claim.
 */
import type { CapsuleVerifyResult, EvidenceSummary, VerifyResult } from './api';
import type { BundleVerdict } from './evidenceVerdict';
import { MISSING_SEAL_WORDS, buildTrustChecks, missingSeal, trustVerdict } from '../components/dashboard/trust/checks';

export type Read<T> =
  | { status: 'idle' }
  | { status: 'running' }
  | { status: 'done'; value: T }
  | { status: 'failed'; error: unknown };

export const IDLE = { status: 'idle' } as const;
export const RUNNING = { status: 'running' } as const;

export type Tone = 'success' | 'failure' | 'pending' | 'neutral';

export interface Mark {
  tone: Tone;
  word: string;
  failed?: boolean;
}

export interface CompletenessAnswer {
  ok: boolean;
  assertion?: Record<string, unknown>;
  error?: string;
  seal_status?: string;
  seal_reason?: string;
}

export interface BundleAnswer {
  /** The newest listed bundle of the run, or null. */
  bundle: EvidenceSummary | null;
  /** Listed bundles of the run. */
  count: number;
  /** Bundles the server listed, and whether it left older ones out. */
  searched: number;
  cut: boolean;
  /** Listed bundles that failed their check and may hold this run; the list cannot say. */
  unattributed: number;
  result: VerifyResult | null;
  verdict: BundleVerdict | null;
}

/**
 * The listed bundles of a run, and how many more may be its. `run_id` is the bundle's own file
 * name unless exactly one signed run verified, and `run_ids` lists every run only of a bundle
 * that passed: a failed one may hold this run whatever it names.
 */
export function bundlesOfRun(listed: EvidenceSummary[], runId: string) {
  const mine: EvidenceSummary[] = [];
  let unattributed = 0;
  for (const b of listed) {
    const signed = b.run_ids ?? [];
    if (signed.includes(runId) || (b.run_id === runId && (signed.length === 0 || !b.verified))) mine.push(b);
    else if (!b.verified) unattributed += 1;
  }
  return { mine, unattributed };
}

/** Counts read from a capsule whose seal does not verify are not even a claim of the run. */
export const brokenSeal = (a: CompletenessAnswer) =>
  a.seal_status === 'invalid' || a.seal_status === 'digest_mismatch';

/** No seal, and the server says one was there: not the same as a run that was never sealed. */
export const removedSeal = (r: CapsuleVerifyResult) =>
  r.sealed === false && Boolean(r.tampered || r.inconsistent);

export const attributionNote = (n: number) =>
  `${n} listed bundle${n === 1 ? '' : 's'} failed the check and could not be attributed to runs; ${
    n === 1 ? 'it' : 'one of them'} may belong to this run.`;

const NOT_RUN: Mark = { tone: 'neutral', word: 'Not run' };
const CHECKING: Mark = { tone: 'neutral', word: 'Checking…' };

/** How a read that gave no answer is named. */
export function failureMark(error: unknown): Mark {
  const { status, message } = (error ?? {}) as { status?: unknown; message?: unknown };
  if (status === 401 || status === 403) return { tone: 'pending', word: 'Not permitted' };
  // The framework's own 404: the route is not mounted. Any other 404 is about the run.
  const noRoute = status === 404 && typeof message === 'string' && /^(404 )?not found$/i.test(message.trim());
  if (noRoute || status === 405 || status === 501) return { tone: 'neutral', word: 'Not available here' };
  return { tone: 'pending', word: 'Could not check' };
}

function markOf<T>(read: Read<T>, done: (value: T) => Mark): Mark {
  if (read.status === 'idle') return NOT_RUN;
  if (read.status === 'running') return CHECKING;
  return read.status === 'failed' ? failureMark(read.error) : done(read.value);
}

export function sealMark(read: Read<CapsuleVerifyResult>): Mark {
  return markOf(read, (r) => {
    if (removedSeal(r)) return { tone: 'failure', word: 'Failed', failed: true };
    if (r.sealed === false) {
      const state = missingSeal(r);
      return state === 'record-unusable'
        ? { tone: 'pending', word: 'Could not check' }
        : { tone: 'neutral', word: MISSING_SEAL_WORDS[state] };
    }
    const { tone } = trustVerdict(r, buildTrustChecks(r));
    if (tone === 'passed') return { tone: 'success', word: 'Passed' };
    if (tone === 'failed') return { tone: 'failure', word: 'Failed', failed: true };
    if (tone === 'neutral') return { tone: 'neutral', word: 'No verdict' };
    return { tone: 'pending', word: r.capture_incomplete ? 'Capture incomplete' : 'Partly established' };
  });
}

const sum = (counts: unknown): number =>
  Object.values((counts ?? {}) as Record<string, unknown>).reduce<number>(
    (total, n) => total + (typeof n === 'number' ? n : 0), 0,
  );

/** Counted records, and records capture says it dropped or nobody can read. */
export function completenessCounts(assertion: Record<string, unknown> | undefined) {
  return {
    records: sum(assertion?.event_counts),
    lost: sum(assertion?.dropped_counts) + sum(assertion?.unreadable_counts),
  };
}

export function completenessMark(read: Read<CompletenessAnswer>): Mark {
  return markOf(read, (a) => {
    if (brokenSeal(a)) return { tone: 'failure', word: 'Seal broken', failed: true };
    if (!a.ok) return { tone: 'pending', word: 'Could not check' };
    return completenessCounts(a.assertion).lost > 0
      ? { tone: 'pending', word: 'Gaps counted' }
      : { tone: 'neutral', word: 'Claimed' };
  });
}

export function bundleMark(read: Read<BundleAnswer>): Mark {
  return markOf(read, ({ verdict, result, cut, unattributed }) => {
    if (!verdict) {
      if (unattributed > 0) return { tone: 'pending', word: 'Cannot tell' };
      return cut ? { tone: 'pending', word: 'List cut' } : { tone: 'neutral', word: 'None yet' };
    }
    // A pass of the newest one found says nothing when a newer one may be hidden.
    if (verdict.status === 'pass') {
      return cut || unattributed > 0
        ? { tone: 'pending', word: 'Partly established' }
        : { tone: 'success', word: 'Passed' };
    }
    if (verdict.status === 'fail') return { tone: 'failure', word: 'Failed', failed: true };
    if (verdict.status === 'none') return { tone: 'pending', word: 'Could not check' };
    return { tone: 'pending', word: result?.signer_trust === 'anchored' ? 'Partly established' : 'Signer not pinned' };
  });
}

export interface Answer {
  tone: Tone;
  title: string;
  proves: string | null;
  doesNotProve: string | null;
  notes: string[];
}

function bundleNotes(read: Read<BundleAnswer>): string[] {
  if (read.status !== 'done') return ['The evidence bundle could not be checked.'];
  const { verdict, cut, unattributed } = read.value;
  const notes: string[] = [];
  const newest = `The newest ${cut ? 'listed ' : ''}evidence bundle of this run`;
  if (verdict) notes.push(verdict.status === 'pass' ? `${newest} passed its check.` : `${newest}: ${verdict.message}`);
  else if (!cut && unattributed === 0) notes.push('This run has no evidence bundle yet.');
  if (unattributed > 0) notes.push(attributionNote(unattributed));
  if (cut) notes.push('The server’s list of bundles was cut, so older bundles were not searched.');
  return notes;
}

/** The answer to "can this run's evidence be handed to a reviewer, and what does it prove?" */
export function answerOf(
  seal: Read<CapsuleVerifyResult>,
  completeness: Read<CompletenessAnswer>,
  bundle: Read<BundleAnswer>,
): Answer {
  if ([seal, completeness, bundle].some((r) => r.status === 'running')) {
    return { tone: 'neutral', title: 'Checking…', proves: null, doesNotProve: null, notes: [] };
  }
  const result = seal.status === 'done' ? seal.value : null;
  const sealed = result !== null && result.sealed !== false;
  const checks = sealed ? buildTrustChecks(result) : [];
  const passed = (id: string) => checks.some((c) => c.id === id && c.status === 'passed');

  const notes = bundleNotes(bundle);
  // The server's words say why there is no seal; for a run never sealed, the headline says it all.
  if (result?.sealed === false
    && (missingSeal(result) !== 'never-sealed' || result.sealed_manifest_digest_status === 'removal_not_checked')) {
    notes.unshift(result.message ?? `${MISSING_SEAL_WORDS[missingSeal(result)]}.`);
  }
  if (completeness.status === 'done' && brokenSeal(completeness.value)) {
    notes.push(`The capsule’s seal does not verify: ${completeness.value.seal_reason || completeness.value.seal_status}`);
  }
  const counted = completeness.status === 'done' && completeness.value.ok ? completenessCounts(completeness.value.assertion) : null;
  if (!counted) notes.push('The capture’s own account could not be read.');
  else if (counted.lost > 0) notes.push(`Capture counted ${counted.lost} records it dropped or cannot read.`);

  const sealState = sealMark(seal);
  const bundleState = bundleMark(bundle);
  const completenessState = completenessMark(completeness);
  const failed = [
    (sealState.failed || completenessState.failed) && 'the seal check',
    bundleState.failed && 'the evidence bundle check',
  ].filter(Boolean);
  if (failed.length > 0) {
    return {
      tone: 'failure',
      title: `Do not hand this over: ${failed.join(' and ')} failed`,
      proves: 'Nothing you can rely on: a check failed.',
      doesNotProve: null,
      notes,
    };
  }

  let title: string;
  if (seal.status !== 'done') {
    title = sealState.word === 'Not permitted'
      ? 'Not checked: this token may not check the seal'
      : sealState.word === 'Not available here'
        ? 'Not checked: this server cannot check the seal'
        : 'Not checked: the seal could not be read';
  } else if (!sealed) {
    const state = missingSeal(seal.value);
    title = state === 'record-unusable'
      ? MISSING_SEAL_WORDS[state]
      : `${MISSING_SEAL_WORDS[state]}: nothing about this run is checked`;
  } else {
    const verdict = trustVerdict(seal.value, checks);
    title = verdict.tone === 'passed' ? 'Every seal check passed.' : verdict.headline;
    if (verdict.notCovered) notes.push(verdict.notCovered);
  }

  const unchanged = passed('signature') && passed('evidence-binding') && passed('manifest-binding');
  const signer = passed('signer-identity');
  const proves = unchanged
    ? `The files the seal lists are unchanged since they were signed.${signer ? ' The signer is one this server trusts.' : ''}`
    : sealed
      ? 'Not enough to show that the files are unchanged. See the seal checks.'
      : 'Nothing about the files of this run.';
  const doesNotProve = `That what was recorded is true, or that capture recorded everything.${
    sealed && !signer ? ' Who signed it: the signer is not trusted here.' : ''}`;

  const noBundle = bundle.status === 'done' && !bundle.value.verdict
    && !bundle.value.cut && bundle.value.unattributed === 0;
  const clean = sealState.tone === 'success' && counted?.lost === 0
    && (bundleState.tone === 'success' || noBundle);
  return { tone: clean ? 'success' : 'pending', title, proves, doesNotProve, notes };
}
