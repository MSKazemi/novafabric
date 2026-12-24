/**
 * Replay workspace for one run (issue #269, first slice).
 *
 * Shows, per replay mode, what it executes, whether tools run live, whether the
 * network is reachable, what this capsule's replayability report says, and the exact
 * `nova replay` command to copy. Opening it only reads (`GET …/replayability`); it
 * never starts a replay. Modes that execute nothing can be started through the Runs
 * tab's confirm dialog when the server reports them startable; modes that re-run the
 * workload are copy-only. Replay results already written for the run are listed with
 * their recorded fidelity verdict and per-call provenance (read-only).
 */
import { useCallback, useEffect, useId, useState } from 'react';
import { api } from '../../lib/api';
import type { ReplayabilityView, RunSummary } from '../../lib/api';
import type { RunAction } from '../dashboard/tabs/runs/types';
import ModeCard from './ModeCard';
import ReplayabilityReport from './ReplayabilityReport';
import ReplayProvenance from './ReplayProvenance';
import { REPLAY_MODES, mockedDryRunCommand, replayCommand, startBlockedReason, startableAction } from './modes';
import CapabilityGate from '../ui/CapabilityGate';
import { FEATURE_CAPABILITY } from '../../lib/featureGate';
import type { DiffPair } from '../../lib/diffUrlState';
import { readFailureText } from '../../lib/capabilityState';

export interface ReplayWorkspaceProps {
  run: RunSummary;
  /** The capsule directory; commands address it by path, which works from any directory. */
  capsulePath: string;
  /** Opens the Runs tab's confirmation dialog for a read-only replay action. */
  onAction: (run: RunSummary, action: RunAction) => void;
  /** Opens the comparison of the run and one of its replays in the app. */
  onCompareReplay?: (pair: DiffPair) => void;
  /** Injectable for tests; defaults to the server API. */
  load?: (runId: string) => Promise<ReplayabilityView>;
}

/**
 * #283: the workspace reads `…/replayability` only when the server may serve it
 * (`replay_workspace` in /api/version); otherwise the shared "not available here" state.
 */
export default function ReplayWorkspace(props: ReplayWorkspaceProps) {
  return (
    <CapabilityGate gate={FEATURE_CAPABILITY.replayWorkspace}>
      <ReplayWorkspaceBody {...props} />
    </CapabilityGate>
  );
}

function ReplayWorkspaceBody({ run, capsulePath, onAction, onCompareReplay, load = api.getReplayability }: ReplayWorkspaceProps) {
  const headingId = useId();
  const [state, setState] = useState<{ runId: string; view: ReplayabilityView | null; error: string | null } | null>(null);
  const [tick, setTick] = useState(0);
  const [copyMessage, setCopyMessage] = useState('');

  useEffect(() => {
    let cancelled = false;
    setState(null);
    load(run.run_id).then(
      view => {
        if (cancelled) return;
        // A 200 body of `{ ok: false, error }` is a failure, not an empty report: showing it
        // as one would read "could not be classified" / "server does not report replays".
        const body = view as unknown as { ok?: unknown; error?: unknown } | null;
        if (body && typeof body === 'object' && body.ok === false) {
          const why = typeof body.error === 'string' && body.error.trim() ? body.error : 'the server answered ok: false';
          setState({ runId: run.run_id, view: null, error: why });
          return;
        }
        setState({ runId: run.run_id, view, error: null });
      },
      (e: unknown) => {
        // A refusal reads as one, a missing route as that (#283).
        if (!cancelled) setState({ runId: run.run_id, view: null, error: readFailureText(e) });
      },
    );
    return () => { cancelled = true; };
  }, [run.run_id, load, tick]);

  // Never show another run's report (a late response for the previous selection).
  const current = state?.runId === run.run_id ? state : null;
  const view = current?.view ?? null;
  const summary = view?.current ?? null;
  const ref = capsulePath || run.run_id;

  const onCopy = useCallback(async (command: string, what: string) => {
    try {
      await navigator.clipboard.writeText(command);
      setCopyMessage(`Copied the ${what}.`);
    } catch {
      setCopyMessage('Clipboard unavailable. Select the command text and copy it manually.');
    }
  }, []);

  return (
    <section aria-labelledby={headingId} className="p-4 space-y-4">
      <div className="space-y-1">
        <h4 id={headingId} className="text-sm font-medium text-[var(--color-text)]">Replay workspace</h4>
        <p className="text-xs text-[var(--color-text-muted)] max-w-prose">
          What each <code className="font-mono">nova replay</code> mode would do with this run. Opening this view
          only reads the capsule — it starts nothing. The dashboard can start only the modes that execute nothing,
          and asks for confirmation first. Modes that re-run the workload are marked side-effecting and are
          copy-only: run them in a terminal.
        </p>
      </div>

      <ReplayabilityReport
        view={view}
        loading={current === null}
        error={current?.error ?? null}
        onRetry={() => setTick(t => t + 1)}
      />

      <ReplayProvenance view={view} loading={current === null} capsuleRef={capsulePath} runId={run.run_id} onCompare={onCompareReplay} />

      <ul aria-label="Replay modes" className="grid gap-3 lg:grid-cols-2">
        {REPLAY_MODES.map(mode => {
          const action = startableAction(mode, view?.dashboard_modes);
          return (
            <ModeCard
              key={mode.id}
              mode={mode}
              command={replayCommand(mode, ref)}
              checkCommand={mode.cliMode === 'mocked' ? mockedDryRunCommand(ref) : null}
              summary={summary}
              onStart={action ? () => onAction(run, action) : null}
              startBlockedReason={action ? startBlockedReason(mode, view?.mode_access) : null}
              onCopy={onCopy}
            />
          );
        })}
      </ul>

      <p className="text-xs text-[var(--color-text-faint)] max-w-prose">
        There is no <code className="font-mono">live</code> mode: <code className="font-mono">nova replay</code> calls
        a model or runs a tool live only where a mode above says so. The dashboard&apos;s
        {' '}<em>Dry-run policy check</em> action is <code className="font-mono">--mode forensic --dry-run</code> (tool
        policy decisions only); the mocked-mode check above is the CLI&apos;s <code className="font-mono">--dry-run</code>.
      </p>

      <p role="status" aria-live="polite" className="text-xs text-[var(--color-text-muted)] min-h-[1rem]">{copyMessage}</p>
    </section>
  );
}
