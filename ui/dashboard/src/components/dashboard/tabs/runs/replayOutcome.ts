/**
 * The toast a replay action ends with (#269). Its tone follows the replay's
 * real outcome: success only for a completed result, error for a failed,
 * aborted (refused) or incomplete one. The Runs tab used to flash a
 * success-toned "Forensic replay failure" and "Semantic analysis complete"
 * whatever the server answered. A completed semantic replay that had nothing
 * to compare (tool-call-only turns, one response) is `info`: neither.
 *
 * Status vocabulary (`ReplayResult.status` on the server): `success`,
 * `failure`, `aborted`, `dry_run`. Anything else, or none, is not a success.
 */
import { refusalStatus } from '../../../../lib/capabilityState';
import { replayReportCounts, replayReportGap } from './replayReport';
import type { ReplayResult, RunAction } from './types';
import { tenthPercent } from '../../../../lib/chartFormat';

export type ReplayAction = Extract<RunAction, 'replay' | 'dry-run' | 'semantic' | 'exact'>;

export interface ReplayFlash {
  tone: 'success' | 'error' | 'info';
  text: string;
}

const LABEL: Record<ReplayAction, string> = {
  replay: 'Forensic replay',
  'dry-run': 'Replay dry-run',
  semantic: 'Semantic replay',
  exact: 'Exact replay check',
};

export function isReplayAction(action: RunAction): action is ReplayAction {
  return action === 'replay' || action === 'dry-run' || action === 'semantic' || action === 'exact';
}

const MAX_REASON = 200;

function shortId(r: ReplayResult): string {
  const id = typeof r.replay_id === 'string' ? r.replay_id : '';
  return id ? ` (id: ${id.slice(0, 10)}…)` : '';
}

/** The recorded refusal or error message, if the result carries one. */
function reason(r: ReplayResult): string | null {
  const msg = r.error && typeof r.error === 'object' ? r.error.message : undefined;
  const text = typeof msg === 'string' && msg.trim() ? msg.trim()
    : typeof r.divergence_reason === 'string' && r.divergence_reason.trim() ? r.divergence_reason.trim()
    : null;
  if (!text) return null;
  return text.length > MAX_REASON ? `${text.slice(0, MAX_REASON)}…` : text;
}

function statusText(r: ReplayResult): string {
  return typeof r.status === 'string' && r.status ? r.status : 'no status';
}

function notCompleted(action: ReplayAction, r: ReplayResult): ReplayFlash {
  const why = reason(r);
  const exit = r.status === 'failure' && r.exit_code != null ? ` — exit code ${r.exit_code}` : '';
  return {
    tone: 'error',
    text: `${LABEL[action]} ${statusText(r)}${exit}${why ? `: ${why}` : ''}${shortId(r)}`,
  };
}

export function replayActionFlash(action: ReplayAction, r: ReplayResult): ReplayFlash {
  if (action === 'dry-run') {
    // A refusal before anything ran is recorded as `dry_run` with an `error`.
    if (r.status === 'dry_run' && r.error) {
      const why = reason(r);
      return { tone: 'error', text: `Replay dry-run refused${why ? `: ${why}` : ''}${shortId(r)}` };
    }
    if (r.status !== 'dry_run') return notCompleted(action, r);
    const denied = replayReportCounts(r.dry_run_report).denied;
    const gap = denied ? null : replayReportGap(r.dry_run_report);
    return {
      tone: denied > 0 ? 'error' : gap ? 'info' : 'success',
      text: gap ? `Dry-run: ${gap}` : `Dry-run: ${denied} tool(s) would be denied`,
    };
  }
  if (r.status !== 'success') return notCompleted(action, r);
  if (action === 'semantic') {
    if (typeof r.similarity_score !== 'number') {
      const why = reason(r);
      // Completed with nothing to compare is healthy; lines it could not read are not.
      const unread = r.env_warnings?.some(w => w.field === 'model-calls.jsonl');
      return {
        tone: unread ? 'error' : 'info',
        text: `Semantic replay: no similarity score${why ? ` — ${why}` : ''}`,
      };
    }
    return {
      tone: 'success',
      text: `Semantic analysis complete — similarity: ${tenthPercent(r.similarity_score)}%`,
    };
  }
  if (action === 'exact') {
    return r.exact_eligible === true
      ? { tone: 'success', text: 'Exact eligibility: ✓ eligible' }
      : { tone: 'error', text: 'Exact eligibility: ✗ not eligible' };
  }
  return { tone: 'success', text: `${LABEL[action]} success${shortId(r)}` };
}

/**
 * The toast for a replay request that threw. A client deadline (`TimeoutError`,
 * ServeTimeoutError in lib/api.ts) is not a failed replay: the server may still
 * be running it, so the text says so and never says "failed". A 401 or 403 is a
 * refusal by the server, said as one (#283), never "failed": that word reads as
 * if the replay had run.
 */
export function replayActionErrorText(action: ReplayAction, e: unknown): string {
  const name = e && typeof e === 'object' ? (e as { name?: unknown }).name : undefined;
  const message = e instanceof Error ? e.message : String(e);
  const refused = refusalStatus(e);
  if (refused !== null) {
    return `${LABEL[action]} refused by the server (HTTP ${refused}): ${message}`;
  }
  if (name === 'TimeoutError') {
    return `${LABEL[action]} timed out in the console (${message}). `
      + 'The replay may still be running on the server: check the recorded replays before starting another.';
  }
  return `${LABEL[action]} failed: ${message}`;
}
