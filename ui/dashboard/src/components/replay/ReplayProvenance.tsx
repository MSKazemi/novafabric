/**
 * Recorded replay results of one run, with their outcome provenance (issue #269,
 * second slice). Read from `GET /api/runs/{id}/replayability` → `recorded_replays`:
 * each result's fidelity verdict exactly as `replay_result.yaml` records it, the
 * counters of what was not served or not observed, and — for a mocked replay — one
 * row per call from the replay capsule: served from the capsule, ran live, refused or
 * unmatched. Read-only: nothing here starts, repeats or deletes a replay.
 */
import { useId } from 'react';
import Badge from '../ui/primitives/Badge';
import type { RecordedReplay, ReplayabilityView } from '../../lib/api';
import { shellQuote } from './modes';
import { callsOf, checkOutcome, faithfulCaveats, notServedRows, provenanceLabel, verdictView } from './provenance';

const LABEL = 'text-[10px] uppercase tracking-wider text-[var(--color-text-faint)] font-mono';

function CallsTable({ replay }: { replay: RecordedReplay }) {
  const calls = callsOf(replay);
  if (replay.calls_state === 'over_limit' || replay.calls_state === 'invalid') {
    return (
      <p role="alert" className="text-xs text-[var(--color-status-pending)]">
        Per-call provenance is unavailable: {replay.calls_error ?? replay.calls_state}. The counts above still apply.
      </p>
    );
  }
  if (replay.calls_state === 'absent') {
    return (
      <p className="text-xs text-[var(--color-text-muted)]">
        {replay.mode === 'mocked'
          ? 'This result has no replay capsule beside it (written before replay capsules existed), so per-call provenance was not recorded.'
          : 'Per-call provenance is recorded only by mocked replays, which write a replay capsule beside the result.'}
      </p>
    );
  }
  if (calls.length === 0) {
    return <p className="text-xs text-[var(--color-text-muted)]">The replay capsule records no model or tool call.</p>;
  }
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-xs">
        <caption className="sr-only">Per-call provenance of replay {replay.replay_id}</caption>
        <thead>
          <tr className="text-left">
            <th scope="col" className={`${LABEL} py-1 pr-3`}>#</th>
            <th scope="col" className={`${LABEL} py-1 pr-3`}>Call</th>
            <th scope="col" className={`${LABEL} py-1 pr-3`}>Name</th>
            <th scope="col" className={`${LABEL} py-1 pr-3`}>Provenance</th>
            <th scope="col" className={`${LABEL} py-1`}>Surface</th>
          </tr>
        </thead>
        <tbody>
          {calls.map((call, i) => {
            const label = provenanceLabel(call);
            return (
              <tr key={`${call.stream}-${call.call_id ?? i}-${i}`} className="border-t border-[var(--color-border)]">
                <td className="py-1 pr-3 font-mono text-[var(--color-text-faint)]">{i + 1}</td>
                <td className="py-1 pr-3 font-mono text-[var(--color-text-muted)]">{call.stream}</td>
                <td className="py-1 pr-3 font-mono text-[var(--color-text)] break-all">
                  {call.name ?? <span className="text-[var(--color-text-faint)]">not recorded</span>}
                  {call.provider ? <span className="text-[var(--color-text-faint)]"> ({call.provider})</span> : null}
                  {call.mutation_class ? <span className="text-[var(--color-text-faint)]"> · {call.mutation_class}</span> : null}
                </td>
                <td className="py-1 pr-3">
                  <Badge tone={label.tone}>{label.text}</Badge>
                  <span className="sr-only"> — {label.detail}</span>
                </td>
                <td className="py-1 font-mono text-[var(--color-text-muted)]">{call.surface ?? '—'}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
      {replay.calls_not_listed > 0 && (
        <p className="mt-1 text-xs text-[var(--color-text-faint)]">
          {replay.calls_not_listed} more call{replay.calls_not_listed === 1 ? '' : 's'} not listed here.
        </p>
      )}
    </div>
  );
}

function ReplayEntry({ replay, capsuleRef, open }: { replay: RecordedReplay; capsuleRef: string; open: boolean }) {
  const verdict = verdictView(replay);
  const caveats = faithfulCaveats(replay);
  const notServed = notServedRows(replay);
  const checks = Array.isArray(replay.fidelity?.checks) ? replay.fidelity.checks : [];
  const unchecked = Array.isArray(replay.fidelity?.unchecked) ? replay.fidelity.unchecked : [];
  // Mocked and intervention replays write a capsule beside the result (`nova diff` input).
  const canCompare = capsuleRef !== '' && (replay.mode === 'mocked' || replay.mode === 'intervention');
  return (
    <li className="rounded border border-[var(--color-border)] bg-[var(--color-bg-sunken)]">
      <details open={open}>
        <summary className="cursor-pointer px-3 py-2 text-xs flex flex-wrap items-center gap-2">
          <code className="font-mono text-[var(--color-text)] break-all">{replay.replay_id}</code>
          <span className="font-mono uppercase text-[var(--color-text-faint)]">{replay.mode ?? 'mode not recorded'}</span>
          <span className="text-[var(--color-text-muted)]">status {replay.status ?? 'not recorded'}</span>
          {verdict.label
            ? <Badge tone={verdict.tone}>fidelity: {verdict.label}</Badge>
            : <Badge tone="neutral">no fidelity verdict</Badge>}
          {replay.start_time && <span className="text-[var(--color-text-faint)] font-mono">{replay.start_time}</span>}
        </summary>
        <div className="px-3 pb-3 space-y-3">
          <p className="text-xs text-[var(--color-text-muted)]">
            {verdict.label ? <><strong className="text-[var(--color-text)]">{verdict.label}</strong>: {verdict.meaning}</> : verdict.meaning}
            {' '}The process status (<code className="font-mono">{replay.status ?? '?'}</code>) is how the replayed
            command ended; the verdict is whether it reproduced the recorded run.
          </p>
          {replay.fidelity?.reason && (
            <p className="text-xs text-[var(--color-text-muted)]">Reason: {replay.fidelity.reason}</p>
          )}
          {caveats.map(c => (
            <p key={c} role="note" className="text-xs text-[var(--color-status-pending)]">{c}</p>
          ))}
          {unchecked.length > 0 && (
            <p className="text-xs text-[var(--color-text-muted)]">
              Not covered by the verdict (not recorded for this capsule):{' '}
              {unchecked.map((u, i) => <span key={u}>{i ? ', ' : ''}<code className="font-mono">{u}</code></span>)}
            </p>
          )}
          {replay.divergence_reason && (
            <p className="text-xs text-[var(--color-text-muted)]">Divergence: {replay.divergence_reason}</p>
          )}

          {checks.length > 0 && (
            <div>
              <h6 className={`${LABEL} mb-1`}>Fidelity checks, as recorded</h6>
              <ul className="space-y-1 text-xs">
                {checks.map((c, i) => {
                  const outcome = checkOutcome(c.equal);
                  return (
                    <li key={`${c.name}-${i}`} className="flex flex-wrap items-center gap-2">
                      <code className="font-mono text-[var(--color-text)]">{c.name}</code>
                      <Badge tone={outcome.tone}>{outcome.text}</Badge>
                      {c.advisory ? <span className="text-[var(--color-text-faint)]">advisory — never decides the verdict</span> : null}
                      {c.note ? <span className="text-[var(--color-text-muted)]">{c.note}</span> : null}
                    </li>
                  );
                })}
              </ul>
            </div>
          )}

          <div>
            <h6 className={`${LABEL} mb-1`}>Not served or not observed</h6>
            {notServed.length === 0 ? (
              <p className="text-xs text-[var(--color-text-faint)]">Not reported by this result.</p>
            ) : (
              <ul className="flex flex-wrap gap-x-4 gap-y-1 text-xs font-mono">
                {notServed.map(r => (
                  <li key={r.key}>
                    <span className={r.value > 0 ? 'text-[var(--color-status-pending)]' : 'text-[var(--color-text)]'}>{r.value}</span>{' '}
                    <span className="text-[var(--color-text-muted)]">{r.label}</span>
                  </li>
                ))}
              </ul>
            )}
          </div>

          <div>
            <h6 className={`${LABEL} mb-1`}>Per-call provenance</h6>
            <CallsTable replay={replay} />
          </div>

          <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 text-xs">
            <dt className="text-[var(--color-text-faint)]">result</dt>
            <dd className="font-mono text-[var(--color-text-muted)] break-all">{replay.replay_dir}</dd>
            {canCompare && (
              <>
                <dt className="text-[var(--color-text-faint)]">compare</dt>
                <dd className="font-mono text-[var(--color-text-muted)] break-all select-all">
                  nova diff {shellQuote(capsuleRef)} {shellQuote(replay.replay_dir)}
                </dd>
              </>
            )}
          </dl>
        </div>
      </details>
    </li>
  );
}

export interface ReplayProvenanceProps {
  view: ReplayabilityView | null;
  loading: boolean;
  /** The original capsule's directory, for the compare command; '' hides that command. */
  capsuleRef: string;
}

export default function ReplayProvenance({ view, loading, capsuleRef }: ReplayProvenanceProps) {
  const headingId = useId();
  const replays = Array.isArray(view?.recorded_replays) ? view.recorded_replays : undefined;
  // Directories past the server's scan bound were never examined: an older replay may exist.
  const notScanned = typeof view?.recorded_replays_dirs_not_scanned === 'number' ? view.recorded_replays_dirs_not_scanned : 0;
  return (
    <section aria-labelledby={headingId} className="rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-raised)] p-4 space-y-3">
      <h4 id={headingId} className="text-sm font-medium text-[var(--color-text)]">Recorded replays</h4>
      <p className="text-xs text-[var(--color-text-muted)] max-w-prose">
        Replay results already written for this run (in <code className="font-mono">$NOVAFABRIC_HOME/replays</code> or
        beside the capsule), newest first. Each verdict is shown exactly as the replay recorded it; nothing is re-run.
      </p>
      {loading && <p className="text-xs text-[var(--color-text-muted)]">Looking for recorded replays…</p>}
      {!loading && view && replays === undefined && (
        <p className="text-xs text-[var(--color-text-muted)]">This server does not report recorded replays.</p>
      )}
      {!loading && view?.recorded_replays_error && (
        <p role="alert" className="text-xs text-[var(--color-status-failure)]">
          Could not list recorded replays: {view.recorded_replays_error}. Whether any exist is unknown.
        </p>
      )}
      {!loading && replays && replays.length === 0 && !view?.recorded_replays_error && notScanned === 0 && (
        <p className="text-xs text-[var(--color-text-muted)]">
          No replay of this run has been recorded where this server looks. A replay written with{' '}
          <code className="font-mono">--output-dir</code> elsewhere is not listed.
        </p>
      )}
      {!loading && replays && replays.length > 0 && (
        <ul aria-label="Recorded replays" className="space-y-2">
          {replays.map((r, i) => <ReplayEntry key={`${r.replay_dir}`} replay={r} capsuleRef={capsuleRef} open={i === 0} />)}
        </ul>
      )}
      {!loading && (view?.recorded_replays_not_listed ?? 0) > 0 && (
        <p className="text-xs text-[var(--color-text-faint)]">
          {view?.recorded_replays_not_listed} older replay{view?.recorded_replays_not_listed === 1 ? '' : 's'} not listed.
        </p>
      )}
      {!loading && notScanned > 0 && !view?.recorded_replays_error && (
        <p role="note" className="text-xs text-[var(--color-status-pending)]">
          {replays && replays.length === 0 ? 'No replay of this run was found in the directories examined, but ' : ''}
          {notScanned} older director{notScanned === 1 ? 'y was' : 'ies were'} not examined (the server reads only the
          newest names per directory), so older replays of this run may not be listed.
        </p>
      )}
    </section>
  );
}
