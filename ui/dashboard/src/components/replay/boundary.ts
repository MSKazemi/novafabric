/**
 * What each replay mode runs live, serves from the record and blocks — one wording for
 * the mode cards, the confirm dialog and the results, so they cannot disagree.
 *
 * Checked against `replay/_engine.py`, `_policy.py`, `_flags.py` and `_dispatcher.py`.
 * It describes the command the dashboard shows or starts, which carries no `--allow-*`
 * flag. Change the engine and these sentences together.
 */
import type { WorkspaceModeId } from './modes';

export interface ReplayBoundary {
  live: string;
  recorded: string;
  blocked: string;
}

export const BOUNDARY_TERMS = [
  ['live', 'Runs live'],
  ['recorded', 'Served from the record'],
  ['blocked', 'Blocked'],
] as const;

const NO_WORKLOAD = 'Nothing to block: no workload runs.';
const NOTHING_LIVE = 'Nothing: the captured command is not run, and no model or tool is called.';

export const REPLAY_BOUNDARIES: Record<WorkspaceModeId | 'dry-run', ReplayBoundary> = {
  forensic: {
    live: NOTHING_LIVE,
    recorded: 'Nothing is served: the recorded calls are only read and counted.',
    blocked: NO_WORKLOAD,
  },
  'dry-run': {
    live: NOTHING_LIVE,
    recorded: 'Nothing is served: the recorded calls are only checked.',
    blocked: NO_WORKLOAD,
  },
  semantic: {
    live: NOTHING_LIVE,
    recorded: 'Nothing is served: the recorded model responses are only compared with each other.',
    blocked: NO_WORKLOAD,
  },
  exact: {
    live: NOTHING_LIVE,
    recorded: 'Nothing is served: env.lock, the recorded model calls and tool schemas are only checked.',
    blocked: NO_WORKLOAD,
  },
  mocked: {
    live: 'The captured command, every tool replay does not intercept (HTTP, shell, files, undeclared functions), and a model call the capsule never recorded that goes through a client replay does not intercept (that one fails the replay after it was sent).',
    recorded: 'Recorded model responses on supported surfaces, and recorded results of matched intercepted tools.',
    blocked: 'An intercepted call with no matching recording is refused. A capsule that records a call replay cannot serve is refused before anything runs. The network and file writes are not blocked.',
  },
  'mocked-permissive': {
    live: 'The captured command, every tool replay does not intercept, model calls on surfaces replay does not serve or intercept, and an unmatched intercepted tool declared with mutation class "none".',
    recorded: 'Matched model responses and intercepted tool results. A supported model call with no recorded response gets an empty reply.',
    blocked: 'Other unmatched intercepted tool calls (no --allow-* flag is set), and unmatched calls to a tool replay.yaml marks allow: false. The network and file writes are not blocked.',
  },
  intervention: {
    live: 'The captured command, its tools (a substituted tool result does not reach the re-run), and model calls on surfaces replay does not intercept.',
    recorded: 'Recorded model responses on supported surfaces, including the substituted one.',
    blocked: 'Do not rely on anything being blocked: it runs permissively. The network is not blocked.',
  },
};

/**
 * The boundary that applied to a result, or null when this cannot be told from the result
 * (a mocked or intervention re-run: its per-call rows say what happened).
 */
export function appliedBoundary(mode: string | null | undefined, status: string | null | undefined): ReplayBoundary | null {
  if (status === 'dry_run') return REPLAY_BOUNDARIES['dry-run'];
  if (mode === 'forensic' || mode === 'semantic' || mode === 'exact') return REPLAY_BOUNDARIES[mode];
  return null;
}

/** The boundary as one sentence run, for the confirm dialog. */
export function boundarySentence(b: ReplayBoundary): string {
  return BOUNDARY_TERMS.map(([key, term]) => `${term}: ${b[key]}`).join(' ');
}
