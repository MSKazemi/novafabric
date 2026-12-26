/**
 * Triage panel (issue #276, experimental): from one alert or incident, the
 * exact run(s) it links to, its verification state, a timeline in words, and
 * the next safe actions as copyable CLI commands. An incident's loaded runs
 * also link their Integrity checks, and following a link from it keeps the
 * incident in the history entry Back returns to.
 *
 * Read-only apart from one explicit action: the requests are `GET /api/runs/{id}` for
 * the runs the record itself names (so the server's own authorization decides
 * what is shown) and the shared, cached `GET /api/version` capability read that
 * decides whether a linked view is served; no command is executed from here. When a run cannot be
 * loaded the panel says so with the server's message — it never fills in a
 * status or a path it did not receive. The one write is on an alert's panel:
 * "Open incident from this alert" (OpenIncidentFromAlert), which opens the
 * incident form in a dialog and changes nothing until the operator submits it.
 */
import { Fragment, useEffect, useId, useState, type MouseEvent } from 'react';
import { api, ServeApiError, type FullCapsule } from '../../../lib/api';
import Drawer from '../../ui/primitives/Drawer';
import Badge from '../../ui/primitives/Badge';
import StatusMark from '../../ui/primitives/StatusMark';
import CopyButton from '../../ui/CopyButton';
import LoadError from '../../ui/LoadError';
import { DEADLINE_NOTE, renderCommand, type TriageModel } from './triageModel';
import EvidenceLinks from './EvidenceLinks';
import { RUN_VIEW_GATE } from './evidenceRefs';
import { isPlainLeftClick } from '../InvestigationLinks';
import { isUnavailable, unavailableProps, useCapabilityState, type CapabilityState } from '../../../lib/featureGate';
import { writeUrlParams } from '../../../lib/useUrlState';
import OpenIncidentFromAlert from './OpenIncidentFromAlert';
import { investigationHref, type InvestigationLinkContext, type InvestigationTarget } from '../../../lib/investigationContext';

/** At most this many linked runs are loaded; the rest are listed by id only. */
export const MAX_LOADED_RUNS = 5;

type RunState =
  | { state: 'loading' }
  | {
      state: 'ok';
      status: string | null;
      createdAt: string | null;
      capsulePath: string | null;
      capsuleAvailable: boolean;
    }
  | { state: 'error'; message: string; httpStatus: number | null };

export interface TriagePanelProps {
  model: TriageModel;
  onClose: () => void;
  /** Test seam: capability states by name, used instead of the shared store's answer. */
  capabilities?: Readonly<Record<string, CapabilityState>>;
  /** Injected for tests; defaults to the dashboard API client. */
  loadRun?: (runId: string) => Promise<FullCapsule>;
  /** In-app navigation for the evidence links; without it they navigate as normal page loads. */
  onInvestigate?: (target: InvestigationTarget, ctx: InvestigationLinkContext) => void;
}

/** Same-page deep link to one run in the Runs tab. A full navigation, so Back returns here. */
export function runHref(runId: string): string {
  const p = new URLSearchParams({ tab: 'runs', run: runId });
  return `${typeof window === 'undefined' ? '' : window.location.pathname}?${p.toString()}`;
}

/** Same-page deep link that opens the Diff tab on these runs. */
export function diffHref(runIds: string[]): string {
  const p = new URLSearchParams({ run_ids: runIds.join(',') });
  return `${typeof window === 'undefined' ? '' : window.location.pathname}?${p.toString()}`;
}

/** Deterministic, timezone-explicit rendering of an ISO time (UTC). */
/**
 * Why nothing is shown for a run that could not be loaded. A refusal is worded as a refusal
 * (the run may well exist), a 404 as missing, and anything else as unknown: the old text
 * guessed "deleted" for every failure, including a 403.
 */
export function runLoadFailureReason(httpStatus: number | null): string {
  if (httpStatus === 401 || httpStatus === 403) {
    return 'the server refused access to this run, so it is not known whether it exists.';
  }
  if (httpStatus === 404) return 'the server has no run with this id (it may have been deleted).';
  return 'the server did not answer with this run, so its state is unknown.';
}

export function formatAt(iso: string): string {
  const ms = Date.parse(iso);
  if (Number.isNaN(ms)) return iso;
  return new Date(ms).toISOString().replace('T', ' ').replace(/\.\d+Z$/, ' UTC').replace(/Z$/, ' UTC');
}

/** A time that may break between its date and the rest, never inside the date. */
function DueAt({ iso }: { iso: string }) {
  const [date, ...rest] = formatAt(iso).split(' ');
  return (
    <time dateTime={iso}>
      <span className="whitespace-nowrap">{date}</span>
      {rest.length > 0 ? ` ${rest.join(' ')}` : null}
    </time>
  );
}

function summarize(run: FullCapsule): RunState {
  const m = (run.manifest ?? {}) as Record<string, unknown>;
  return {
    state: 'ok',
    status: typeof m.status === 'string' ? m.status : null,
    createdAt: typeof m.created_at === 'string' ? m.created_at : null,
    capsulePath: typeof run.capsule_path === 'string' && run.capsule_path ? run.capsule_path : null,
    capsuleAvailable: run.capsule_available !== false,
  };
}

/** What the linked-run loads came to, in one sentence for the status region. */
export function loadSummary(ids: readonly string[], runs: Record<string, RunState>): string {
  const n = ids.length;
  const noun = `linked run${n === 1 ? '' : 's'}`;
  const states = ids.map((id) => runs[id]?.state ?? 'loading');
  if (states.includes('loading')) return `Loading ${n} ${noun}…`;
  const failed = states.filter((st) => st === 'error').length;
  const ok = n - failed;
  return failed === 0
    ? `Loaded ${ok} of ${n} ${noun}.`
    : `Loaded ${ok} of ${n} ${noun}; ${failed} could not be loaded.`;
}

const sectionTitle = 'text-2xs font-mono uppercase tracking-wider text-[var(--color-text-faint)] mb-2';
const linkClass = 'text-[var(--color-accent)] underline underline-offset-2 hover:no-underline focus-visible:outline focus-visible:outline-2';

/**
 * The Integrity checks of a run the server returned. Offered only when its capsule is on disk:
 * without it there is nothing for the view to check.
 */
function RunEvidence({ runId, capsuleAvailable, capability, onFollow }: {
  runId: string;
  capsuleAvailable: boolean;
  capability?: CapabilityState;
  onFollow?: (e: MouseEvent) => void;
}) {
  const live = useCapabilityState(RUN_VIEW_GATE.capability);
  const state = capability ?? live;
  if (!capsuleAvailable) {
    return <p className="text-[var(--color-text-muted)]">No Integrity checks to open: the capsule is not on disk.</p>;
  }
  if (isUnavailable(state)) {
    const p = unavailableProps(RUN_VIEW_GATE, state);
    return (
      <p role="note" className="text-[var(--color-status-pending)]">
        Not available here: {p.feature} — {p.reason} To enable:{' '}
        <code className="font-mono">{p.enable}</code> ({p.enableNote}).
      </p>
    );
  }
  return (
    <p className="text-[var(--color-text-muted)]">
      <a
        href={investigationHref('evidence', { runId })}
        className={linkClass}
        onClick={onFollow}
        aria-label={`Open Integrity checks of run ${runId}`}
      >
        Open Integrity checks
      </a>
      . Nothing is verified until you press Verify there.
    </p>
  );
}

export default function TriagePanel({
  model, onClose, loadRun = api.getRun, onInvestigate, capabilities,
}: TriagePanelProps) {
  const ids = {
    record: useId(),
    runs: useId(),
    verify: useId(),
    timeline: useId(),
    actions: useId(),
  };
  const loaded = model.runIds.slice(0, MAX_LOADED_RUNS);
  const notLoaded = model.runIds.slice(MAX_LOADED_RUNS);
  const [runs, setRuns] = useState<Record<string, RunState>>(() =>
    Object.fromEntries(loaded.map((id) => [id, { state: 'loading' } as RunState])),
  );

  const runKey = loaded.join('\n');
  useEffect(() => {
    let live = true;
    setRuns(Object.fromEntries(loaded.map((id) => [id, { state: 'loading' } as RunState])));
    for (const id of loaded) {
      loadRun(id)
        .then((run) => { if (live) setRuns((prev) => ({ ...prev, [id]: summarize(run) })); })
        .catch((e: unknown) => {
          if (!live) return;
          const httpStatus = e instanceof ServeApiError ? e.status : null;
          const message = e instanceof Error ? e.message : String(e);
          setRuns((prev) => ({ ...prev, [id]: { state: 'error', message, httpStatus } }));
        });
    }
    return () => { live = false; };
    // runKey captures `loaded`; loadRun is stable for a given caller.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [runKey]);

  // IncidentsTab reopens `?incident=<id>`, so the entry being left names this incident.
  // Alerts have no such address yet.
  const keepPlace = model.kind === 'incident'
    ? (e: MouseEvent) => {
      if (isPlainLeftClick(e)) writeUrlParams({ tab: 'incidents', incident: model.recordId }, 'replace');
    }
    : undefined;

  const capsuleDirFor = (runId: string | undefined): string | null => {
    if (!runId) return null;
    const s = runs[runId];
    return s && s.state === 'ok' ? s.capsulePath : null;
  };

  return (
    <Drawer title={`Triage — ${model.title}`} onClose={onClose} widthClass="max-w-2xl">
      <div className="space-y-6 text-xs">
        <p className="text-[var(--color-text-muted)]">
          {model.kind === 'alert' ? 'Alert' : 'Incident'}{' '}
          <code className="font-mono text-[var(--color-text)]">{model.recordId}</code>.{' '}
          {model.kind === 'alert'
            ? 'Nothing on this panel runs a command; the only record it can change is a new incident you open from it.'
            : 'Read-only: nothing on this panel runs a command or changes a record.'}
        </p>

        {model.record && (
          <section aria-labelledby={ids.record}>
            <h4 id={ids.record} className={sectionTitle}>Record and reporting deadlines</h4>
            <dl className="mb-3 grid grid-cols-[auto_1fr] gap-x-3 gap-y-0.5 text-[var(--color-text-muted)]">
              {model.record.fields.map((f) => (
                <Fragment key={f.label}>
                  <dt>{f.label}</dt>
                  <dd className="font-mono break-words text-[var(--color-text)]">
                    {f.time ? formatAt(f.value) : f.value}
                    {f.note && <span className="block font-sans text-[var(--color-text-muted)]">{f.note}</span>}
                  </dd>
                </Fragment>
              ))}
            </dl>
            {model.record.deadlines.length === 0 ? (
              <p className="text-[var(--color-text-muted)]">The server computed no reporting deadline for this record.</p>
            ) : (
              <div
                role="region"
                aria-label={`Reporting deadlines of ${model.recordId}`}
                tabIndex={0}
                className="overflow-x-auto rounded border border-[var(--color-border)] focus-visible:outline focus-visible:outline-2 focus-visible:outline-[var(--color-accent)]"
              >
                <table aria-label={`Reporting deadlines of ${model.recordId}`} className="w-full border-collapse text-left">
                  <thead>
                    <tr className="border-b border-[var(--color-border-strong)] text-[var(--color-text-muted)]">
                      {['Obligation and basis', 'Due', 'State'].map((column) => (
                        <th key={column} scope="col" className="px-2 py-1.5 font-medium">{column}</th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {model.record.deadlines.map((d) => (
                      <tr key={`${d.obligation}-${d.due}`} className="border-b border-[var(--color-border)] last:border-b-0 align-top">
                        {/* The basis sits under the obligation, so the table fits a phone and the
                            state of a deadline is never off screen. */}
                        <th scope="row" className="px-2 py-1.5 font-medium text-[var(--color-text)]">
                          {d.obligation}
                          <span className="mt-0.5 block font-normal text-[var(--color-text-muted)]">{d.basis}</span>
                        </th>
                        <td className="px-2 py-1.5 font-mono text-[var(--color-text)]"><DueAt iso={d.due} /></td>
                        <td className="px-2 py-1.5 text-[var(--color-text)]">
                          <span className="inline-flex items-start gap-1.5">
                            {d.overdue && <StatusMark tone="failure" size={12} />}
                            {d.state}
                          </span>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
            <p className="mt-2 text-[var(--color-text-muted)]">{DEADLINE_NOTE}</p>
          </section>
        )}

        <section aria-labelledby={ids.runs}>
          <h4 id={ids.runs} className={sectionTitle}>Linked runs</h4>
          {loaded.length > 0 && (
            // One region that exists before the loads finish, so the outcome is announced
            // (WCAG 4.1.3); the per-run lines below are not live regions of their own.
            <p role="status" className="sr-only" data-testid="triage-runs-status">{loadSummary(loaded, runs)}</p>
          )}
          {model.failedCapsule && (
            <dl className="mb-2 grid grid-cols-[auto_1fr] gap-x-3 gap-y-0.5 text-[var(--color-text-muted)]">
              <dt>failed capsule</dt>
              <dd className="font-mono break-all text-[var(--color-text)]">
                {model.failedCapsule.dir ?? 'directory not recorded (alert predates this field)'}
              </dd>
              <dt>seal capsule id</dt>
              <dd className="font-mono break-all">{model.failedCapsule.capsuleId ?? 'not recorded'}</dd>
            </dl>
          )}
          {model.claimedRun && (
            <div role="note" aria-label="Run claim, not verified" className="mb-2 rounded border border-[color-mix(in_oklab,var(--color-status-pending)_45%,transparent)] bg-[var(--color-pending-tint)] px-3 py-2 space-y-1">
              <p className="text-[var(--color-text)]">
                <Badge tone="pending">not verified</Badge>{' '}
                Claimed run <code className="font-mono">{model.claimedRun.runId}</code>
              </p>
              <p className="text-[var(--color-text-muted)]">{model.claimedRun.caveat}</p>
              <p className="text-[var(--color-text-muted)]">Its links are under “What this alert points to”.</p>
            </div>
          )}
          {model.unsafeRunIds.length > 0 && (
            <p role="note" className="mb-2 text-[var(--color-status-failure)]">
              Not a plain run id, so not loaded or linked:{' '}
              {model.unsafeRunIds.map((id, i) => (
                <span key={id}>{i > 0 && ', '}<code className="font-mono">{JSON.stringify(id)}</code></span>
              ))}
            </p>
          )}
          {model.runIds.length === 0 ? (model.noRunReason ? (
            <div role="note" className="rounded border border-[var(--color-border)] bg-[var(--color-bg-raised)] px-3 py-2 space-y-1">
              <p className="font-semibold text-[var(--color-text)]">{model.noRunReason}</p>
              {model.noRunHint && <p className="text-[var(--color-text-muted)]">{model.noRunHint}</p>}
            </div>
          ) : null) : (
            <ul className="space-y-2">
              {loaded.map((id) => {
                const s = runs[id] ?? { state: 'loading' };
                return (
                  <li key={id} className="rounded border border-[var(--color-border)] px-3 py-2 space-y-1" aria-busy={s.state === 'loading'}>
                    <div className="flex items-center justify-between gap-2">
                      <code className="font-mono text-[var(--color-text)] truncate">{id}</code>
                      <a href={runHref(id)} className={linkClass} onClick={keepPlace} aria-label={`Open run ${id} in the Runs tab`}>
                        Open run
                      </a>
                    </div>
                    {s.state === 'loading' && <p className="text-[var(--color-text-faint)]">Loading run…</p>}
                    {s.state === 'error' && (
                      <LoadError
                        what="this run"
                        error={Object.assign(new Error(s.message), { status: s.httpStatus })}
                        note={`${s.httpStatus ? `HTTP ${s.httpStatus}. ` : ''}Nothing is shown in its place — ${runLoadFailureReason(s.httpStatus)}`}
                      />
                    )}
                    {s.state === 'ok' && (
                      <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-0.5 text-[var(--color-text-muted)]">
                        <dt>status</dt>
                        <dd className="font-mono">{s.status ?? 'not recorded'}</dd>
                        <dt>created</dt>
                        <dd className="font-mono">{s.createdAt ? formatAt(s.createdAt) : 'not recorded'}</dd>
                        <dt>capsule</dt>
                        <dd className="font-mono break-all">
                          {s.capsulePath ?? 'no path recorded'}
                          {!s.capsuleAvailable && (
                            <span className="block text-[var(--color-status-pending)]">
                              The capsule directory is missing on disk — only indexed metadata is available.
                            </span>
                          )}
                        </dd>
                      </dl>
                    )}
                    {s.state === 'ok' && (
                      <RunEvidence
                        runId={id}
                        capsuleAvailable={s.capsuleAvailable}
                        capability={capabilities?.[RUN_VIEW_GATE.capability]}
                        onFollow={keepPlace}
                      />
                    )}
                  </li>
                );
              })}
              {notLoaded.length > 0 && (
                <li className="text-[var(--color-text-muted)]">
                  {notLoaded.length} more linked run{notLoaded.length === 1 ? '' : 's'} not loaded here:{' '}
                  {notLoaded.map((id, i) => (
                    <span key={id}>
                      {i > 0 && ', '}
                      <a href={runHref(id)} className={linkClass} onClick={keepPlace}>{id}</a>
                    </span>
                  ))}
                </li>
              )}
            </ul>
          )}
          {model.runIds.length >= 2 && (
            <p className="mt-2">
              <a href={diffHref(model.runIds.slice(0, 2))} className={linkClass} onClick={keepPlace}>
                Compare {model.runIds[0]} and {model.runIds[1]} in Diff
              </a>
            </p>
          )}
        </section>

        <EvidenceLinks refs={model.evidenceRefs} capabilities={capabilities} onOpen={onInvestigate} />

        <section aria-labelledby={ids.verify}>
          <h4 id={ids.verify} className={sectionTitle}>Verification</h4>
          {model.verify.kind === 'failed-recorded' ? (
            <p className="text-[var(--color-text-muted)]">
              <Badge tone="danger" dot>seal failed</Badge>{' '}
              Recorded by <code className="font-mono">{model.verify.source}</code> at{' '}
              <time dateTime={model.verify.at}>{formatAt(model.verify.at)}</time>. This panel did not re-run the
              check; the verify command below re-checks it now.
            </p>
          ) : (
            <p className="text-[var(--color-text-muted)]">
              <Badge tone="neutral">not checked here</Badge>{' '}
              This panel does not run verification. Use the verify command below
              {model.runIds.length ? '' : ' once a run is known'}.
            </p>
          )}
          {model.firstDivergence ? (
            <p className="mt-2 text-[var(--color-text-muted)]">
              First divergence:{' '}
              <code className="font-mono text-[var(--color-text)] break-all">{model.firstDivergence.path}</code>{' '}
              ({model.firstDivergence.reason || 'changed'}
              {model.firstDivergence.divergent_files !== null && model.firstDivergence.divergent_files > 1
                ? `, ${model.firstDivergence.divergent_files} files diverge`
                : ''}
              ) — file granularity; no record inside the file is named.
            </p>
          ) : model.verify.kind === 'failed-recorded' ? (
            <p className="mt-2 text-[var(--color-text-muted)]">
              No first divergence was recorded with this alert (the seal may predate per-file digests, the
              failure may be in the signature or log rather than a file, or the alert predates this field).
            </p>
          ) : model.runIds.length >= 2 ? (
            <p className="mt-2 text-[var(--color-text-muted)]">
              No diff is stored for these runs. Open them in Diff, or run the diff command below.
            </p>
          ) : null}
        </section>

        <section aria-labelledby={ids.timeline}>
          <h4 id={ids.timeline} className={sectionTitle}>What happened</h4>
          <ol className="space-y-1.5">
            {model.timeline.map((t, i) => (
              <li key={i} className="grid grid-cols-[11rem_1fr] gap-2">
                {t.at ? (
                  <time dateTime={t.at} className="font-mono text-[var(--color-text-faint)]">{formatAt(t.at)}</time>
                ) : (
                  <span className="font-mono text-[var(--color-text-faint)]">no time recorded</span>
                )}
                <span className="text-[var(--color-text)]">{t.text}</span>
              </li>
            ))}
          </ol>
        </section>

        <section aria-labelledby={ids.actions}>
          <h4 id={ids.actions} className={sectionTitle}>Next safe actions</h4>
          <p className="mb-2 text-[var(--color-text-muted)]">
            Copy and run these in a terminal on the host that holds the capsules. Nothing here runs from the browser.
          </p>
          <ul className="space-y-2">
            {model.commands.map((c) => {
              const line = renderCommand(c, capsuleDirFor(c.needsCapsuleDir));
              return (
                <li key={line} className="rounded border border-[var(--color-border)] px-3 py-2 space-y-1">
                  <div className="flex items-start justify-between gap-2">
                    <code className="font-mono text-[var(--color-text)] break-all">{line}</code>
                    <CopyButton text={line} label="Copy" />
                  </div>
                  <p className="text-[var(--color-text-muted)]">{c.purpose}</p>
                  {line.includes('<capsule-dir-of-') && (
                    <p className="text-[var(--color-text-faint)]">
                      The capsule directory appears here once the run loads; until then the placeholder must be replaced.
                    </p>
                  )}
                </li>
              );
            })}
          </ul>
        </section>

        {model.kind === 'alert' && (
          <OpenIncidentFromAlert eventType={model.title} alertId={model.recordId} claimedRun={model.claimedRun} />
        )}
      </div>
    </Drawer>
  );
}
