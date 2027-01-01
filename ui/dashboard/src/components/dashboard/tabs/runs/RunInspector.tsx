/**
 * Run detail area: parent/child hierarchy block, view switcher
 * (Inspect / Trace / Events / Secrets / Forensics / Replay modes / Children / Replay result) and the
 * per-view panes. A run that did not succeed opens with its failure reason first (#268); the Trace
 * waterfall, Thread and Swimlane tabs and the Events view share the selected event (`?event=`, #268 second and third slices). Extracted verbatim from the former RunsTab monolith —
 * behavior frozen.
 */
import { useEffect, useRef, useState, type ReactNode } from 'react';
import { clsx } from 'clsx';
import { api } from '../../../../lib/api';
import type { RunSummary, FullCapsule, RedactionProof, ForensicsTimeline } from '../../../../lib/api';
import CapsuleInspector from '../../../capsule/CapsuleInspector';
import TraceView from '../../../capsule/TraceView';
import ForensicsTimelinePanel from '../../../capsule/ForensicsTimelinePanel';
import CapabilityGate from '../../../ui/CapabilityGate';
import { FEATURE_CAPABILITY } from '../../../../lib/featureGate';
import { ErrorBox, Loading } from '../../helpers';
import SecretScanPanel from './SecretScanPanel';
import SegmentedControl from '../../../ui/primitives/SegmentedControl';
import { CapsuleSummary, IntegrityPanel, LineageNeighbours } from './ExplorerPanels';
import { ForensicResultPane, SemanticResultPane, ExactResultPane } from './ReplayResultPanes';
import BoundaryList from '../../../replay/BoundaryList';
import { appliedBoundary } from '../../../replay/boundary';
import ReplayWorkspace from '../../../replay/ReplayWorkspace';
import EventInspector from './EventInspector';
import EvidenceNotice from './EvidenceNotice';
import UnloadedRecords from './UnloadedRecords';
import { RUN_DETAIL_ID } from './useRunFocus';
import { traceTotals, unloadedLists } from './runPages';
import type { RunRest } from './useRunDetail';
import { runEventsFor } from './eventModel';
import Button from '../../../ui/primitives/Button';
import { RunFailureBanner } from './FailurePanels';
import { CaptureIncompleteBadge, CaptureIncompleteNotice, isCaptureIncomplete } from './CaptureIncomplete';
import { callViewsNotDrawn, firstFailureTarget, traceSelection } from './traceSync';
import type { DetailView, ReplayResult, RunAction } from './types';
import InvestigationLinks from '../../InvestigationLinks';
import type { InvestigationLinkContext, InvestigationTarget } from '../../../../lib/investigationContext';
import type { DiffPair } from '../../../../lib/diffUrlState';
import { useBeforeHistoryMove } from '../../../../lib/useUrlState';
import SkippedLineageNote from './SkippedLineageNote';
import SealInvalidBadge from './SealInvalidBadge';
import SealStatusNotice from '../../../ui/SealStatusNotice';
import LoadError from '../../../ui/LoadError';
import { shortId } from '../../../../lib/shortId';
import { textList } from '../../../../lib/runUtils';
import EmptyState from '../../../ui/EmptyState';
import OperationStatus from '@/components/ui/OperationStatus';
import CliEquivalent from '../../../ui/CliEquivalent';
import { novaCommand, pathWord } from '../../../../lib/shell';

export interface SecretsState {
  runId: string;
  proof: RedactionProof | null;
  loading: boolean;
  error: string | null;
}

export interface ChildrenState {
  runId: string;
  loading: boolean;
  data: { child_count: number; children: Array<{ run_id: string; status: string | null; edge_type: string | null; exit_code: number | null; seal_invalid?: boolean }>; skipped_lines?: number; seal_status?: string; seal_reason?: string } | null;
  error: string | null;
}

export interface ForensicsState {
  runId: string;
  loading: boolean;
  data: ForensicsTimeline | null;
  error: string | null;
}

export interface RunInspectorProps {
  selected: RunSummary | null;
  capsule: FullCapsule | null;
  detailError: string | null;
  /** The filtered list does not hold the run: `hidden` by the filter, or perhaps only `not-loaded`. */
  outsideFilter?: 'hidden' | 'not-loaded' | null;
  runs: RunSummary[] | null;
  isDistributed: boolean;
  detailView: DetailView;
  setDetailView: (v: DetailView) => void;
  replayResult: { runId: string; result: ReplayResult } | null;
  secretsState: SecretsState | null;
  childrenState: ChildrenState | null;
  forensicsState: ForensicsState | null;
  onSelect: (r: RunSummary) => void;
  /** Open a run by id (lineage neighbour, deep link) even if it is not listed. */
  onSelectId?: (runId: string) => void;
  onAction: (run: RunSummary, action: RunAction) => void;
  onCompareTo?: (ids: string[]) => void;
  /** Opens the comparison of the run and one of its replays, as a history entry. */
  onCompareReplay?: (pair: DiffPair) => void;
  /** The Events view's selected event (`?event=`); '' = the first observed failure. */
  selectedEventKey?: string;
  /** `browse`: one step of moving through the event list with the keys. */
  onSelectEvent?: (key: string, how?: 'browse') => void;
  /** The part of a long run that is not read yet; without it the run is taken as whole. */
  rest?: RunRest;
  /** Closes the run: the way back to the list on a narrow screen, which shows one of the two. */
  onClose?: () => void;
  /** #255 — open another tab (Lineage) on this run and event; without it the link is a page load. */
  onInvestigate?: (target: InvestigationTarget, ctx: InvestigationLinkContext) => void;
  /** Shown above the hint while no run is open: the run aggregates and failed runs. */
  overview?: ReactNode;
}

const SELECT_HINT = (
  <>
    Select a run · use <kbd className="font-mono text-[10px] px-1 py-px rounded bg-[var(--color-bg-sunken)] border border-[var(--color-border)]">j</kbd>/<kbd className="font-mono text-[10px] px-1 py-px rounded bg-[var(--color-bg-sunken)] border border-[var(--color-border)]">k</kbd> to navigate
  </>
);

export default function RunInspector({
  selected,
  capsule,
  detailError,
  outsideFilter = null,
  runs,
  isDistributed,
  detailView,
  setDetailView,
  replayResult,
  secretsState,
  childrenState,
  forensicsState,
  onSelect,
  onSelectId,
  onAction,
  onCompareTo,
  onCompareReplay,
  selectedEventKey,
  onSelectEvent,
  rest: runRest,
  onClose,
  onInvestigate,
  overview,
}: RunInspectorProps) {
  // The last part takes the button that asked for it away: keep the focus in the run.
  const askedMore = useRef(false);
  const rest = runRest && { ...runRest, onLoad: () => { askedMore.current = true; runRest.onLoad(); } };
  const whole = capsule !== null && unloadedLists(capsule).length === 0;
  useEffect(() => {
    if (!whole || !askedMore.current) return;
    askedMore.current = false;
    if (document.activeElement === document.body) document.getElementById(RUN_DETAIL_ID)?.focus({ preventScroll: true });
  }, [whole]);
  // #268 — set by "Open in Events" / "Show in trace": the view they open takes
  // focus once (its selected row), so focus does not fall to <body> when the
  // clicked button unmounts. A plain URL load or view switch leaves it null.
  const [arrival, setArrival] = useState<'events' | 'trace' | null>(null);
  // A linked event may be in the part still being read: the trace is not told of it
  // until then, or it would say once and for all that the event is not there.
  const traceKey = capsule && rest?.loading && selectedEventKey
    && !runEventsFor(capsule).events.some(ev => ev.key === selectedEventKey) ? '' : (selectedEventKey ?? '');
  // Back and Forward between events of the trace: focus on a call follows the selection.
  const traceRef = useRef<HTMLDivElement>(null);
  const runId = capsule?.run_id;
  useEffect(() => { askedMore.current = false; }, [selected?.run_id]);
  useBeforeHistoryMove(() => {
    const q = new URLSearchParams(window.location.search);
    const key = q.get('event') ?? '';
    if (!capsule || q.get('run') !== runId || key === '' || key === selectedEventKey) return;
    if (!traceRef.current?.contains(document.activeElement)) return;
    if (traceSelection(capsule, key).notDrawn === null) setArrival('trace');
  });
  return (
    <section
      id={RUN_DETAIL_ID}
      tabIndex={-1}
      aria-label="Run detail"
      className={clsx('min-w-0 min-h-[400px] overflow-y-auto focus:outline-none', !selected && 'max-lg:hidden')}
    >
      {selected && onClose && (
        <Button size="sm" variant="secondary" className="lg:hidden mb-3" onClick={onClose}>
          <span aria-hidden="true">← </span>Back to runs
        </Button>
      )}
      {selected && outsideFilter && (
        <p
          role="status"
          data-testid="run-outside-filter"
          className="mb-3 rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-raised)] p-3 text-xs text-[var(--color-text)]"
        >
          {outsideFilter === 'hidden'
            ? 'The current filter hides this run in the list.'
            : 'This run is not among the runs loaded with the current filter. The filter may hide it, or it may be further down.'}
          {' '}The open run and its selected event stay as they are.
        </p>
      )}
      {!selected && (overview ? (
        <div className="space-y-3">
          {overview}
          <p className="px-3 text-sm text-[var(--color-text-muted)]">{SELECT_HINT}</p>
        </div>
      ) : (
        <div className="rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-raised)] p-12 text-center h-full flex items-center justify-center">
          <p className="text-sm text-[var(--color-text-muted)]">{SELECT_HINT}</p>
        </div>
      ))}
      {selected && !capsule && !detailError && <Loading />}
      {selected && !capsule && detailError && (
        <div className="rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-raised)] p-8 text-center h-full flex items-center justify-center">
          <LoadError what="run detail" error={detailError} />
        </div>
      )}
      {selected && capsule && (() => {
        // #273: the capture stopped before its final manifest; said in words in the header.
        const incomplete = isCaptureIncomplete(selected, capsule);
        const recordedStatus = selected.status ?? ((capsule.manifest as Record<string, unknown>).status as string | undefined) ?? null;
        return (
        <div>
          {capsule.capsule_available === false && (
            <div className="mb-3 rounded-lg border border-[color-mix(in_oklab,var(--color-status-pending)_40%,transparent)] bg-[var(--color-pending-tint)] p-3 text-sm text-[var(--color-text-muted)]">
              Capsule files are unavailable on disk for this run — showing indexed
              metadata only (status, command, timings). Sub-file sections will be empty.
            </div>
          )}
          {/* Parent/Child hierarchy (DD-1) */}
          {(() => {
            const manifest = capsule.manifest as Record<string, unknown>;
            const capsuleType = manifest.capsule_type as string | undefined;
            const [parentRunId] = textList(manifest.parent_run_id);
            const workerRunIds = textList(manifest.worker_run_ids);

            if (capsuleType === 'worker' && parentRunId) {
              const parentRun = runs?.find(r => r.run_id === parentRunId) ?? null;
              return (
                <div className="mb-3 px-3 py-2 rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-raised)] flex items-center gap-2 text-xs">
                  <span className="text-[var(--color-text-faint)]">Parent run:</span>
                  <button
                    type="button"
                    onClick={() => { if (parentRun) onSelect(parentRun); }}
                    disabled={!parentRun}
                    title={parentRun ? `Jump to parent run ${parentRunId}` : 'Parent run not in current list'}
                    className={clsx(
                      'font-mono px-2 py-px rounded border transition-colors',
                      parentRun
                        ? 'border-[var(--color-accent)] text-[var(--color-accent)] hover:bg-[color-mix(in_oklab,var(--color-accent)_10%,transparent)] cursor-pointer'
                        : 'border-[var(--color-border)] text-[var(--color-text-faint)] cursor-default opacity-60',
                    )}
                  >
                    {shortId(parentRunId, 16)} ↑
                  </button>
                  <span className="text-2xs font-mono uppercase text-[var(--color-text-faint)] px-1.5 py-px rounded bg-[var(--color-bg-sunken)] border border-[var(--color-border)]">
                    worker
                  </span>
                </div>
              );
            }

            if (capsuleType === 'parent' && workerRunIds.length > 0) {
              return (
                <ValidateDistributedBlock runId={capsule.run_id} capsulePath={capsule.capsule_path} workerCount={workerRunIds.length} runs={runs ?? []} workerRunIds={workerRunIds} onJump={(r) => { const found = runs?.find(x => x.run_id === r); if (found) onSelect(found); }} />
              );
            }

            return null;
          })()}

          <header className="mb-3 flex items-center justify-between flex-wrap gap-3">
            <div>
              <div className="flex items-center gap-2 flex-wrap">
                <h2 className="font-mono text-sm text-[var(--color-text)] break-all">{capsule.run_id}</h2>
                {incomplete && <CaptureIncompleteBadge recordedStatus={recordedStatus} />}
              </div>
              <p className="text-[10px] text-[var(--color-text-faint)] mt-0.5 font-mono break-all">{capsule.capsule_path}</p>
            </div>
            {/* View switcher — WAI-ARIA tabs with arrow-key navigation */}
            <SegmentedControl<DetailView>
              aria-label="Run detail view"
              value={detailView}
              onChange={setDetailView}
              segments={[
                { value: 'inspect', label: 'Inspect' },
                { value: 'trace', label: 'Trace' },
                { value: 'events', label: 'Events' },
                { value: 'integrity', label: 'Integrity' },
                { value: 'lineage', label: 'Lineage' },
                { value: 'secrets', label: 'Secrets' },
                { value: 'forensics', label: 'Forensics' },
                { value: 'replay-modes', label: 'Replay modes' },
                ...(isDistributed ? [{ value: 'children' as DetailView, label: 'Children' }] : []),
                ...(replayResult?.runId === selected.run_id ? [{ value: 'replay' as DetailView, label: 'Replay result' }] : []),
              ]}
            />
          </header>
          {/* #255 — this run on the Evidence, Diff and Lineage screens; the views above share it via ?run=. */}
          <InvestigationLinks
            className="mb-3 flex flex-wrap items-center gap-2 text-2xs"
            runId={selected.run_id}
            eventKey={selectedEventKey}
            targets={['run-evidence', 'compare', 'lineage']}
            onOpen={onInvestigate}
          />
          {incomplete && <CaptureIncompleteNotice capsulePath={capsule.capsule_path} recordedStatus={recordedStatus} />}
          {/* In the Trace view a failed part is said at the end of the trace, once. */}
          {rest && (
            <UnloadedRecords
              capsule={capsule}
              rest={detailView === 'trace' && traceTotals(capsule) ? { ...rest, error: null } : rest}
            />
          )}
          <EvidenceNotice capsule={capsule} onOpenIntegrity={() => setDetailView('integrity')} />
          <RunFailureBanner
            run={selected}
            capsule={capsule}
            onInspectEvent={key => { onSelectEvent?.(key); setDetailView('events'); }}
          />
          <CapsuleSummary run={selected} capsule={capsule} onAction={onAction} />
          {detailView === 'integrity' && (
            <IntegrityPanel runId={selected.run_id} capsulePath={capsule.capsule_path} captureIncomplete={incomplete} />
          )}
          {detailView === 'lineage' && (
            <LineageNeighbours
              runId={selected.run_id}
              onOpen={id => (onSelectId ? onSelectId(id) : undefined)}
              onCompareTo={onCompareTo}
            />
          )}
          {detailView === 'inspect' && (
            <CapsuleInspector
              capsuleData={{
                capsule: capsule.manifest as Record<string, unknown>,
                runId: capsule.run_id,
                capsuleYaml: '',
                modelCalls: capsule.model_calls,
                toolCalls: capsule.tool_calls,
                trace: capsule.trace,
                inputs: capsule.inputs ?? [],
                outputs: capsule.outputs ?? [],
              }}
              onCompareTo={onCompareTo ? (rA: string, rB: string) => onCompareTo([rA, rB]) : undefined}
            />
          )}
          {detailView === 'trace' && (() => {
            // #268 — every trace tab and the Events view share the `?event=` selection.
            const sel = traceSelection(capsule, traceKey);
            const totals = traceTotals(capsule);
            return (
              <div ref={traceRef}>
              <TraceView
                trace={capsule.trace}
                modelCalls={capsule.model_calls}
                toolCalls={capsule.tool_calls}
                part={totals ? {
                  totals,
                  // After a change the notice above asks to read the run again.
                  more: rest && !rest.changed && rest.step > 0 ? { load: rest.onLoad, loading: rest.loading, error: rest.error } : undefined,
                } : undefined}
                sync={onSelectEvent ? {
                  rows: sel.rows,
                  selectedKey: traceKey,
                  selectedParentSpanId: sel.selectedParentSpanId,
                  notDrawn: sel.notDrawn,
                  onSelect: onSelectEvent,
                  onOpenDetail: key => { onSelectEvent(key); setArrival('events'); setDetailView('events'); },
                  focusSelected: arrival === 'trace',
                  onFocused: () => setArrival(null),
                  notDrawnInCalls: callViewsNotDrawn(sel),
                  firstFailure: firstFailureTarget(capsule),
                } : undefined}
              />
              </div>
            );
          })()}
          {detailView === 'events' && (
            <EventInspector
              capsule={capsule}
              selectedKey={selectedEventKey}
              onSelectKey={onSelectEvent}
              onOpenIntegrity={() => setDetailView('integrity')}
              onShowInTrace={onSelectEvent ? key => { onSelectEvent(key); setArrival('trace'); setDetailView('trace'); } : undefined}
              focusOnMount={arrival === 'events'}
              onFocused={() => setArrival(null)}
            />
          )}
          {detailView === 'secrets' && (() => {
            const sel = selected;
            return (
              <SecretScanPanel
                runId={sel.run_id}
                capsulePath={capsule.capsule_path}
                proof={secretsState?.runId === sel.run_id ? (secretsState.proof ?? null) : null}
                loading={secretsState?.runId === sel.run_id ? secretsState.loading : true}
                error={secretsState?.runId === sel.run_id ? secretsState.error : null}
                sealed={sel.sealed === true || sel.seal_invalid === true}
                unsealed={sel.unsealed === true}
                onRunRedact={() => onAction(sel, 'redact')}
              />
            );
          })()}
          {detailView === 'forensics' && (() => {
            const fs = forensicsState?.runId === selected.run_id ? forensicsState : null;
            return (
              <div className="p-4">
                <CapabilityGate gate={FEATURE_CAPABILITY.forensicsTimeline}>
                  <ForensicsTimelinePanel
                    data={fs?.data ?? null}
                    loading={fs ? fs.loading : true}
                    error={fs?.error ?? null}
                  />
                </CapabilityGate>
              </div>
            );
          })()}
          {detailView === 'children' && (() => {
            const cs = childrenState?.runId === selected.run_id ? childrenState : null;
            if (!cs || cs.loading) {
              return <div className="p-4 text-xs text-[var(--color-text-faint)]">Loading children…</div>;
            }
            if (cs.error) {
              return <LoadError what="the child runs" error={cs.error} variant="bordered" />;
            }
            if (!cs.data || cs.data.child_count === 0) {
              return (
                <div className="p-4 space-y-2 text-xs text-[var(--color-text-faint)]">
                  <SealStatusNotice source={cs.data} />
                  <SkippedLineageNote count={cs.data?.skipped_lines} />
                  <EmptyState variant="line" message={<>{cs.data?.skipped_lines ? 'No child runs to show.' : 'No child runs.'} Use <code className="font-mono">nova run show --with-children</code> from CLI for distributed runs.</>} />
                </div>
              );
            }
            return (
              <div className="p-4 space-y-2">
                <p className="text-[10px] font-mono uppercase tracking-wider text-[var(--color-text-faint)]">
                  {cs.data.child_count} child run{cs.data.child_count !== 1 ? 's' : ''}
                </p>
                <SealStatusNotice source={cs.data} />
                <SkippedLineageNote count={cs.data.skipped_lines} />
                <div className="space-y-1">
                  {cs.data.children.map((child) => (
                    <div
                      key={child.run_id}
                      className="flex items-center gap-3 text-xs rounded border border-[var(--color-border)] bg-[var(--color-bg-sunken)] px-3 py-1.5 font-mono"
                    >
                      <span className="flex-1 text-[var(--color-text)] truncate">{child.run_id}</span>
                      {child.seal_invalid && <SealInvalidBadge />}
                      {child.edge_type && (
                        <span className="text-2xs px-1.5 py-0.5 rounded border border-[var(--color-border)] text-[var(--color-text-faint)]">
                          {child.edge_type}
                        </span>
                      )}
                      {child.status && (
                        <span className={clsx(
                          'text-2xs px-1.5 py-0.5 rounded',
                          child.status === 'COMPLETED' ? 'text-[var(--color-status-success)]'
                            : child.status === 'FAILED' ? 'text-[var(--color-status-failure)]'
                            : 'text-[var(--color-status-pending)]',
                        )}>
                          {child.status}
                        </span>
                      )}
                    </div>
                  ))}
                </div>
              </div>
            );
          })()}
          {detailView === 'replay-modes' && (
            <ReplayWorkspace run={selected} capsulePath={capsule.capsule_path} onAction={onAction} onCompareReplay={onCompareReplay} />
          )}
          {detailView === 'replay' && replayResult?.runId === selected.run_id && (
            <div className="space-y-4">
              <AppliedBoundary mode={replayResult.result.mode} status={replayResult.result.status} />
              {replayResult.result.mode === 'semantic'
                ? <SemanticResultPane result={replayResult.result} />
                : replayResult.result.mode === 'exact'
                ? <ExactResultPane result={replayResult.result} />
                : <ForensicResultPane result={replayResult.result} />}
            </div>
          )}
        </div>
        );
      })()}
    </section>
  );
}

/** Which of the live / recorded / blocked statements applied to the result shown. */
function AppliedBoundary({ mode, status }: { mode: string; status: string }) {
  const boundary = appliedBoundary(mode, status);
  if (!boundary) return null;
  return (
    <div className="rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-raised)] p-4">
      <BoundaryList boundary={boundary} label="What this replay ran" />
    </div>
  );
}

function ValidateDistributedBlock({
  runId,
  capsulePath,
  workerCount,
  runs,
  workerRunIds,
  onJump,
}: {
  runId: string;
  capsulePath: string;
  workerCount: number;
  runs: RunSummary[];
  workerRunIds: string[];
  onJump: (runId: string) => void;
}) {
  const [result, setResult] = useState<{ ok: boolean; status: string; message: string; exit_code: number; seal_status?: string; seal_reason?: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  async function runValidate() {
    setBusy(true);
    setErr(null);
    setResult(null);
    try {
      const r = await api.validateDistributed(runId);
      setResult(r);
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="mb-3 rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-raised)] p-3 space-y-2">
      <div className="flex items-center justify-between gap-2">
        <div className="flex items-center gap-2 text-xs">
          <span className="text-2xs font-mono uppercase text-[var(--color-accent)] px-1.5 py-px rounded bg-[color-mix(in_oklab,var(--color-accent)_10%,transparent)] border border-[color-mix(in_oklab,var(--color-accent)_30%,transparent)]">
            parent
          </span>
          <span className="text-[var(--color-text-faint)]">{workerCount} worker{workerCount !== 1 ? 's' : ''}</span>
        </div>
        <button
          type="button"
          onClick={runValidate}
          disabled={busy}
          className="px-2.5 py-1 text-[10px] font-mono rounded border border-[var(--color-border)] text-[var(--color-text-muted)] hover:text-[var(--color-text)] hover:border-[var(--color-border-strong)] disabled:opacity-50 transition-colors"
        >
          {busy ? 'Validating…' : 'Validate distributed run'}
        </button>
        <OperationStatus busy={busy} name="Distributed run validation" done={result ? (result.ok ? 'The distributed run is valid.' : 'The distributed run did not validate.') : null} />
      </div>

      {/* Worker list */}
      <div className="flex flex-wrap gap-1.5">
        {workerRunIds.map(wid => {
          const found = runs.find(r => r.run_id === wid);
          return (
            <button
              key={wid}
              type="button"
              onClick={() => onJump(wid)}
              disabled={!found}
              title={found ? `Jump to worker ${wid}` : 'Worker not in current list'}
              className={clsx(
                'font-mono text-2xs px-2 py-px rounded border transition-colors',
                found
                  ? 'border-[var(--color-border)] text-[var(--color-text-muted)] hover:border-[var(--color-accent)] hover:text-[var(--color-accent)] cursor-pointer'
                  : 'border-[var(--color-border)] text-[var(--color-text-faint)] cursor-default opacity-50',
              )}
            >
              {shortId(wid, 12)} ↓
            </button>
          );
        })}
      </div>

      {err && <ErrorBox size="compact" message={err} />}
      {result && <SealStatusNotice source={result} />}
      {result && (
        <div className={clsx(
          'rounded border px-3 py-2 text-xs font-mono',
          result.ok
            ? 'border-[color-mix(in_oklab,var(--color-status-success)_30%,transparent)] bg-[color-mix(in_oklab,var(--color-status-success)_6%,transparent)] text-[var(--color-status-success)]'
            : 'border-[color-mix(in_oklab,var(--color-status-failure)_30%,transparent)] bg-[color-mix(in_oklab,var(--color-status-failure)_6%,transparent)] text-[var(--color-status-failure)]',
        )}>
          <span className="mr-2">{result.ok ? '✓' : '✗'}</span>
          {result.message}
          {result.status && result.status !== 'unknown' && (
            <span className="ml-2 text-2xs">[{result.status}]</span>
          )}
        </div>
      )}

      <CliEquivalent command={novaCommand('nova run validate-distributed', { args: [pathWord(capsulePath)] })} />
    </div>
  );
}
