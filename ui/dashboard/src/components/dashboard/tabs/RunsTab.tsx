/**
 * Runs tab — orchestrating shell over the `./runs/` split.
 *
 * The list, filters, inspector, replay panes, secret-scan panel, and parity
 * panels live in `./runs/` (one cohesive unit each); this file owns the
 * cross-cutting state (selection, detail fetches, action confirm flow) and
 * composition. Extracted verbatim from the former 2.1K-line monolith —
 * behavior frozen; same default export + props.
 */
import { useState, useEffect, useCallback, useMemo, useRef, lazy, Suspense, type ComponentProps } from 'react';
import { api } from '../../../lib/api';
import type { RunSummary } from '../../../lib/api';
import ConfirmDialog from '../ConfirmDialog';
import NotErasedNotice from '../../ui/NotErasedNotice';
import LoadError from '../../ui/LoadError';
import EvidenceCartPanel from '../EvidenceCartPanel';
import { useEvidenceCart } from '../../../lib/evidenceCart';
import { readFailureText } from '../../../lib/capabilityState';
import { FEATURE_CAPABILITY, isUnavailable, useCapabilityState } from '../../../lib/featureGate';
import { Loading } from '../helpers';
import type { Tab } from '../Sidebar';
import type { DetailView, RunAction, RunSort, StatusFilter, ValidationState, ReplayResult } from './runs/types';
import { buildActionMeta, runActionFailureText } from './runs/actionMeta';
import { useRunSearch } from './runs/useRunSearch';
import { replayActionFlash } from './runs/replayOutcome';
import { redactionFlash } from './runs/SealedRedact';
import RunFilters from './runs/RunFilters';
import RunList from './runs/RunList';
import RunInspector, { type SecretsState, type ChildrenState, type ForensicsState } from './runs/RunInspector';
import { CapsuleTreePanel, RunSpoolLineagePanel, ScanSecretsPanel } from './runs/ParityPanels';
import FilterBar from './runs/FilterBar';
import AggregateStrip from './runs/AggregateStrip';
import { FailedRunsStrip } from './runs/FailurePanels';
import { useFilteredRuns } from './runs/useFilteredRuns';
import { useRunDetail } from './runs/useRunDetail';
import ContentSearchEntry from './runs/ContentSearchEntry';
import { useRunFocus } from './runs/useRunFocus';
import { useRunsOverview } from './runs/RunsOverview';
import { useUrlState, URL_STATE_CHANGED, writeUrlParams, type HistoryMode, notifyUrlStateChanged } from '../../../lib/useUrlState';
import type { DiffPair } from '../../../lib/diffUrlState';
import { ignoreSingleKeyShortcut, isTypingTarget, modalDialogOpen } from '../../../lib/shortcuts';
import type { InvestigationLinkContext, InvestigationTarget } from '../../../lib/investigationContext';
import {
  LINKABLE_VIEWS, parseDate, parseScope, parseSort, parseStatus, parseView, type FilterScope,
} from './runs/viewState';
import PartNotice from '../../ui/PartNotice';
import { useToast } from '../../../lib/ToastContext';

/** A run known only by id (deep link) until the list or detail fetch fills it in. */
function stubRun(run_id: string): RunSummary {
  return {
    run_id, status: null, created_at: null, finished_at: null, duration_ms: null,
    exit_code: null, model_call_count: 0, tool_call_count: 0, mutating_tool_count: 0,
    command: [], novafabric_version: null, capsule_path: '',
  };
}

function RunsView({
  onShowSessions,
  onFlash,
  refreshTick,
  onCountChange,
  onNavigate,
  onCompareTo,
  onCompareReplay,
  onInvestigate,
}: {
  onShowSessions: () => void;
  onFlash: (tone: 'success' | 'error' | 'info', text: string) => void;
  refreshTick: number;
  onCountChange?: (n: number | undefined) => void;
  onNavigate?: (tab: Tab) => void;
  onCompareTo?: (ids: string[]) => void;
  /** Opens the comparison of a run and one of its replays. */
  onCompareReplay?: (pair: DiffPair) => void;
  /** #255 — open another view (e.g. Lineage) on the same run and event. */
  onInvestigate?: (target: InvestigationTarget, ctx: InvestigationLinkContext) => void;
}) {
  // ADR-0232 D2 — view state lives in the URL: a pasted link reproduces the
  // view, and committed changes (filter, scope, status) are Back-undoable.
  const [runParam, setRunParam] = useUrlState('run', '');
  // #268 — the Events view's selected event; '' = the first observed failure.
  const [eventParam, setEventParam] = useUrlState('event', '');
  const [selected, setSelectedState] = useState<RunSummary | null>(() => (runParam ? stubRun(runParam) : null));
  const selectedIdRef = useRef<string | null>(runParam || null);
  // Opening or closing a run is a history entry, so Back returns to the run and the event
  // before it. The run and its event are written at once: they are one step, not two.
  const setSelected = useCallback((r: RunSummary | null, how: HistoryMode = 'push') => {
    // An event key names a record of one capsule: a different run starts unselected.
    if (selectedIdRef.current !== (r?.run_id ?? null)) {
      writeUrlParams({ run: r?.run_id ?? null, event: null }, how);
      setEventParam('');
    }
    selectedIdRef.current = r?.run_id ?? null;
    setSelectedState(r);
    setRunParam(r?.run_id ?? '');
  }, [setRunParam, setEventParam]);
  const selectEvent = useCallback((key: string, how?: 'browse') => {
    writeUrlParams({ event: key }, how === 'browse' ? { browse: 'event' } : 'push');
    setEventParam(key);
  }, [setEventParam]);
  const [actionTarget, setActionTarget] = useState<{ run: RunSummary; action: RunAction } | null>(null);
  // Deletes that left data behind, until dismissed; a later delete must not hide an earlier one.
  const [partialDeletes, setPartialDeletes] = useState<{ runId: string; stores?: string[]; residue?: string }[]>([]);
  const [actionBusy, setActionBusy] = useState(false);
  const [search, setSearch] = useUrlState('q', '');
  const [rawStatus, setRawStatus] = useUrlState('status', 'all', { push: true });
  const statusFilter: StatusFilter = parseStatus(rawStatus);
  const setStatusFilter = setRawStatus as (v: StatusFilter) => void;
  const [rawSort, setRawSort] = useUrlState('sort', 'newest');
  const sort: RunSort = parseSort(rawSort);
  const setSort = setRawSort as (v: RunSort) => void;
  const [rawSince, setSince] = useUrlState('since', '', { browse: true });
  const [rawUntil, setUntil] = useUrlState('until', '', { browse: true });
  const since = parseDate(rawSince);
  const until = parseDate(rawUntil);
  const [filterText, setFilterText] = useUrlState('f', '', { push: true });
  const [rawScope, setRawScope] = useUrlState('scope', 'node', { push: true });
  const scope: FilterScope = parseScope(rawScope);
  // The inspector view: linkable views go to the URL; `replay` shows a result
  // produced in this session, so it stays component state (ADR-0232 D2 carve-out).
  const [viewParam, setViewParam] = useUrlState('view', 'inspect');
  const [transientView, setTransientView] = useState<DetailView | null>(null);
  const detailView: DetailView = transientView ?? parseView(viewParam);
  const setDetailView = useCallback((v: DetailView) => {
    if (LINKABLE_VIEWS.includes(v)) { setTransientView(null); setViewParam(v); }
    else setTransientView(v);
  }, [setViewParam]);
  // A palette/deep-link run change must not retain a transient replay pane
  // from the previously selected run.
  useEffect(() => { setTransientView(null); }, [runParam]);
  // Reopening the same run from global search must exit a transient replay view
  // even when its URL ID is unchanged (the hook would otherwise see no change).
  useEffect(() => {
    const onExternalNavigation = () => setTransientView(null);
    window.addEventListener(URL_STATE_CHANGED, onExternalNavigation);
    return () => window.removeEventListener(URL_STATE_CHANGED, onExternalNavigation);
  }, []);

  // ADR-0239 — session evidence cart (references only; resolved at export).
  const cart = useEvidenceCart();
  const [replayResult, setReplayResult] = useState<{ runId: string; result: ReplayResult } | null>(null);
  const filterActive = filterText.trim() !== '';
  const filtered = useFilteredRuns({ filter: filterText.trim(), scope, since, until, refreshTick });

  // The open run's records, read in parts when there are many (ADR-0339). The Trace
  // view opens on the first part and leaves the rest to the user.
  const selectedId = selected?.run_id ?? null;
  const { capsule, error: detailError, rest } = useRunDetail(selectedId, {
    hold: detailView === 'trace',
    seek: eventParam,
  });

  // A run can only have children if it's a distributed (parent/worker) capsule.
  // For ordinary single-process runs the "Children" tab is meaningless and
  // always empty, so we hide it rather than show a perpetual "No child runs".
  const isDistributed = useMemo(() => {
    // A new selected run must never inherit the previous capsule's hierarchy.
    if (!capsule || capsule.run_id !== selected?.run_id) return false;
    const m = capsule.manifest as Record<string, unknown>;
    const workers = m.worker_run_ids;
    return (
      m.capsule_type === 'parent' ||
      m.capsule_type === 'worker' ||
      !!m.parent_run_id ||
      (Array.isArray(workers) && workers.length > 0)
    );
  }, [capsule, selected?.run_id]);
  const [compareA, setCompareA] = useState<string | null>(null);
  // Multi-select state for compare shortcut (at most 2 runs)
  const [checkedIds, setCheckedIds] = useState<string[]>([]);
  const [secretsState, setSecretsState] = useState<SecretsState | null>(null);
  const [secretsReloadTick, setSecretsReloadTick] = useState(0);
  const [childrenState, setChildrenState] = useState<ChildrenState | null>(null);
  const [forensicsState, setForensicsState] = useState<ForensicsState | null>(null);
  const [validationStates, setValidationStates] = useState<Record<string, ValidationState>>({});

  // Cursor search + load-more (B-1), SSE live prepend (B-3), cost summary.
  const {
    runs, setRuns, error, settled, totalApprox, hasMore, loadingMore, liveConnected, liveNotice,
    costMap, refresh, loadMore, truncation,
    liveTracker, capped, listMax,
  } = useRunSearch({
    search, statusFilter, since, until, refreshTick, onCountChange,
    selectedRunId: selected?.run_id ?? null,
  });

  // Where focus goes when the selection moves away from under it.
  const revealRef = useRef<((runId: string) => boolean) | null>(null);
  const focus = useRunFocus({
    selectedId,
    run: runParam,
    event: eventParam,
    settled: capsule !== null || detailError !== null,
    revealRow: runId => revealRef.current?.(runId) ?? false,
  });
  /** The user opens a run (`browse`: steps to it with j/k). */
  const openRun = (r: RunSummary, how?: 'browse') => {
    if (r.run_id !== selectedId) focus.opening(r.run_id);
    setSelected(r, how === 'browse' ? { browse: 'run' } : 'push');
  };
  /** Back to the list, with focus on the row of the run just closed (#280). */
  const closeRun = () => {
    if (selectedId) focus.closing(selectedId);
    setSelected(null);
  };

  // Back/forward (or a pasted link) moved `?run=`: follow it.
  useEffect(() => {
    if (runParam === (selected?.run_id ?? '')) return;
    selectedIdRef.current = runParam || null;
    setSelectedState(runParam ? (runs?.find(r => r.run_id === runParam) ?? stubRun(runParam)) : null);
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [runParam]);

  // A deep-linked run starts as a stub; swap in the real summary once listed. While
  // rendering, not after it: the summary's notices are above the trace, and would push
  // a linked call that was just scrolled into view out of it again.
  if (selected && !selected.capsule_path) {
    const full = [...(runs ?? []), ...(filtered.result?.items ?? [])].find(r => r.run_id === selected.run_id);
    if (full && full !== selected) setSelectedState(full);
  }

  // Keyboard: j/k to move selection in the run list
  useEffect(() => {
    function onKey(e: KeyboardEvent) {
      if (isTypingTarget(e.target)) return;
      if (!runs || runs.length === 0) return;
      // Escape belongs to an open dialog (confirm, palette) — it must not also
      // drop the run selection underneath it.
      if (e.key === 'Escape') {
        if (modalDialogOpen()) return;
        closeRun();
        return;
      }
      // Ctrl/Cmd+K (palette) used to move the selection up as a side effect.
      if (ignoreSingleKeyShortcut(e)) return;
      if (e.key === 'j' || e.key === 'k') {
        const visible = visibleRuns;
        if (visible.length === 0) return;
        const idx = selected ? visible.findIndex(r => r.run_id === selected.run_id) : -1;
        const next = e.key === 'j' ? Math.min(idx + 1, visible.length - 1) : Math.max(idx - 1, 0);
        openRun(visible[next], 'browse');
      }
    }
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  });

  useEffect(() => {
    if (detailView !== 'secrets' || !selected) return;
    const runId = selected.run_id;
    if (secretsState?.runId === runId && !secretsState.loading) return;
    setSecretsState({ runId, proof: null, loading: true, error: null });
    // An answer for a run the reader has left must not replace the state of the open one,
    // which would then read as loading with nothing left to answer it.
    const settle = (next: SecretsState) => setSecretsState(prev => (prev?.runId === runId ? next : prev));
    api.getRedactionProof(runId)
      .then(proof => settle({ runId, proof, loading: false, error: null }))
      .catch(e => settle({ runId, proof: null, loading: false, error: readFailureText(e) }));
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [detailView, selected?.run_id, secretsReloadTick]);

  useEffect(() => {
    if (detailView !== 'children' || !selected) return;
    const runId = selected.run_id;
    if (childrenState?.runId === runId && !childrenState.loading) return;
    setChildrenState({ runId, loading: true, data: null, error: null });
    const settle = (next: ChildrenState) => setChildrenState(prev => (prev?.runId === runId ? next : prev));
    api.getRunChildren(runId)
      .then(r => settle({ runId, loading: false, data: r, error: null }))
      .catch(e => settle({ runId, loading: false, data: null, error: (e as Error).message }));
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [detailView, selected?.run_id]);

  // #283: the forensics route is read only when the server may serve it; the
  // inspector shows the shared "not available here" state otherwise.
  const forensicsGate = useCapabilityState(FEATURE_CAPABILITY.forensicsTimeline.capability);
  const forensicsReadable = !isUnavailable(forensicsGate) && forensicsGate.state !== 'pending';
  useEffect(() => {
    if (detailView !== 'forensics' || !selected || !forensicsReadable) return;
    const runId = selected.run_id;
    if (forensicsState?.runId === runId && !forensicsState.loading) return;
    setForensicsState({ runId, loading: true, data: null, error: null });
    const settle = (next: ForensicsState) => setForensicsState(prev => (prev?.runId === runId ? next : prev));
    api.getRunForensicsTimeline(runId)
      .then(data => settle({ runId, loading: false, data, error: null }))
      .catch(e => settle({ runId, loading: false, data: null, error: readFailureText(e) }));
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [detailView, selected?.run_id, forensicsReadable]);

  // If the view is stuck on "children" but the newly-selected run isn't a
  // distributed capsule (so the Children tab is hidden), fall back to Inspect.
  useEffect(() => {
    if (detailView === 'children' && capsule && !isDistributed) setDetailView('inspect');
  }, [detailView, capsule, isDistributed]);

  const onActionConfirm = useCallback(async () => {
    if (!actionTarget) return;
    const { run, action } = actionTarget;
    setActionBusy(true);
    try {
      if (action === 'export') {
        const res = await api.exportEvidence(run.run_id);
        const note = res.key_autogenerated ? ' (signing key auto-generated)' : '';
        onFlash('success', `Bundle written: ${res.bundle_path} (${res.size_bytes} bytes)${note}`);
      } else if (action === 'replay') {
        const res = await api.forensicReplay(run.run_id);
        const r = res.result as unknown as ReplayResult;
        setReplayResult({ runId: run.run_id, result: r });
        setSelected(run);
        setDetailView('replay');
        const f = replayActionFlash(action, r);
        onFlash(f.tone, f.text);
      } else if (action === 'dry-run') {
        const res = await api.dryRunReplay(run.run_id);
        const r = res.result as unknown as ReplayResult;
        setReplayResult({ runId: run.run_id, result: r });
        setSelected(run);
        setDetailView('replay');
        const f = replayActionFlash(action, r);
        onFlash(f.tone, f.text);
      } else if (action === 'semantic') {
        const res = await api.semanticReplay(run.run_id);
        const r = res.result as unknown as ReplayResult;
        setReplayResult({ runId: run.run_id, result: r });
        setSelected(run);
        setDetailView('replay');
        const f = replayActionFlash(action, r);
        onFlash(f.tone, f.text);
      } else if (action === 'exact') {
        const res = await api.exactReplay(run.run_id);
        const r = res.result as unknown as ReplayResult;
        setReplayResult({ runId: run.run_id, result: r });
        setSelected(run);
        setDetailView('replay');
        const f = replayActionFlash(action, r);
        onFlash(f.tone, f.text);
      } else if (action === 'redact') {
        const res = await api.redact(run.run_id);
        setSecretsState(null);
        setSecretsReloadTick(t => t + 1);
        const f = redactionFlash(res);
        onFlash(f.tone, f.text);
      } else if (action === 'delete') {
        const { not_erased: left, residue } = await api.deleteRun(run.run_id);
        setRuns(prev => prev ? prev.filter(r => r.run_id !== run.run_id) : prev);
        if (selected?.run_id === run.run_id) {
          // Replaced, not added: Back must not lead to a run that is gone.
          setSelected(null, 'replace');
        }
        if (left?.length || residue) {
          setPartialDeletes(prev => [...prev, { runId: run.run_id, stores: left, residue }]);
        } else {
          onFlash('success', `Capsule ${run.run_id} deleted`);
        }
      }
      setActionTarget(null);
    } catch (e) {
      // A replay that outlived the console's deadline may still be running on the server.
      // A 401/403 is a refusal and a 404/501 a route this server does not have,
      // each said as such with the CLI equivalent (#283) — never folded into "failed".
      onFlash('error', runActionFailureText(action, e, buildActionMeta(actionTarget)?.cliEquivalent ?? ''));
    } finally {
      setActionBusy(false);
    }
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [actionTarget, onFlash]);

  const { announce } = useToast();
  // The row shows the answer in place, which is silent: the start and the verdict are said.
  const handleValidate = useCallback(async (runId: string) => {
    announce(`Validation of ${runId}: in progress.`);
    setValidationStates(prev => ({
      ...prev,
      [runId]: { runId, loading: true, result: null, error: null },
    }));
    try {
      const res = await api.validateRun(runId);
      announce(`Validation of ${runId}: ${res.valid ? 'valid' : 'invalid'}.`);
      setValidationStates(prev => ({
        ...prev,
        [runId]: { runId, loading: false, result: { valid: res.valid, errors: res.errors }, error: null },
      }));
    } catch (e) {
      announce(`Validation of ${runId} failed: ${(e as Error).message}`);
      setValidationStates(prev => ({
        ...prev,
        [runId]: { runId, loading: false, result: null, error: (e as Error).message },
      }));
    }
  }, [announce]);

  // Must be declared before early returns to satisfy React's Rules of Hooks
  // With a filter applied the list is the filter's selection (ADR-0232 D1),
  // otherwise the cursor-paginated search.
  const listRuns = filterActive ? (filtered.result?.items ?? []) : runs;
  const visibleRuns = useMemo(() => {
    if (!listRuns) return [];
    return listRuns.slice().sort((a, b) => {
      if (sort === 'newest') return (b.created_at ?? '').localeCompare(a.created_at ?? '');
      if (sort === 'oldest') return (a.created_at ?? '').localeCompare(b.created_at ?? '');
      if (sort === 'longest') return (b.duration_ms ?? 0) - (a.duration_ms ?? 0);
      return (a.duration_ms ?? 0) - (b.duration_ms ?? 0);
    });
  }, [listRuns, sort]);

  // The open run stays open when a filter leaves it out of the list; the detail then says
  // so. Only a whole list proves the filter hides it: else the run may be further down.
  const listState = filterActive
    ? filtered.result && !filtered.loading && !filtered.error
      ? { whole: filtered.result.complete && !filtered.result.truncated }
      : null
    : settled && !error && (search.trim() !== '' || statusFilter !== 'all' || since !== '' || until !== '')
      ? { whole: !hasMore && !capped && !truncation }
      : null;
  const outsideFilter = !selected || !listState || visibleRuns.some(r => r.run_id === selected.run_id)
    ? null
    : listState.whole ? 'hidden' : 'not-loaded';

  const overview = useRunsOverview(selected !== null, (
    <>
      <AggregateStrip
        since={since}
        until={until}
        filterText={filterText}
        statusFilter={statusFilter}
        search={search}
        refreshTick={refreshTick}
      />
      {/* #268 — failed runs first, asked of the server, whatever page is loaded.
          Only for the plain list: a status chip or a filter already is the selection. */}
      {!filterActive && statusFilter === 'all' && (
        <FailedRunsStrip
          search={search}
          since={since}
          until={until}
          refreshTick={refreshTick}
          selectedId={selected?.run_id ?? null}
          onOpen={r => openRun(r)}
        />
      )}
    </>
  ));

  if (error && runs === null) return <LoadError variant="bordered" what="the runs list" error={error} onRetry={refresh} />;
  if (runs === null) return <Loading />;

  const actionMeta = buildActionMeta(actionTarget);

  return (
    <div className="grid grid-cols-1 lg:grid-cols-[320px_minmax(0,1fr)] gap-4 h-full">
      <EvidenceCartPanel onFlash={onFlash} />
      {partialDeletes.length > 0 && (
        <div className="lg:col-span-2 space-y-2">
          {partialDeletes.map(d => (
            <NotErasedNotice
              key={d.runId}
              what={`Capsule ${d.runId} deleted`}
              stores={d.stores}
              residue={d.residue}
              onDismiss={() => setPartialDeletes(prev => prev.filter(p => p.runId !== d.runId))}
            />
          ))}
        </div>
      )}
      {/* Run list panel. Below lg the view is one step at a time: the list, or the open run. */}
      <aside data-runs-list="" className={`${selected ? 'max-lg:hidden ' : ''}rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-raised)] overflow-y-auto flex flex-col`} style={{ maxHeight: 'calc(100vh - 3rem)' }}>
        <RunFilters
          visibleCount={visibleRuns.length}
          totalApprox={filterActive ? (filtered.result?.matched ?? 0) : totalApprox}
          liveConnected={liveConnected}
          liveNotice={liveNotice}
          liveTracker={liveTracker}
          listCap={{ max: listMax, capped }}
          onNavigate={onNavigate}
          onShowSessions={onShowSessions}
          refresh={refresh}
          search={search}
          setSearch={setSearch}
          statusFilter={statusFilter}
          setStatusFilter={setStatusFilter}
          sort={sort}
          setSort={setSort}
          since={since}
          setSince={setSince}
          until={until}
          setUntil={setUntil}
          filterActive={filterActive}
          filterText={filterText}
          filterScope={scope}
          applyFilter={(f, sc) => { setFilterText(f); setRawScope(parseScope(sc)); }}
          contentSearch={<ContentSearchEntry onOpenRun={id => openRun(runs.find(r => r.run_id === id) ?? stubRun(id))} />}
          filterBar={
            <FilterBar
              value={filterText}
              onApply={setFilterText}
              scope={scope}
              onScopeChange={s => setRawScope(s)}
              result={filtered.result}
              loading={filtered.loading}
              waiting={filtered.waiting}
              error={filtered.error}
            />
          }
        />
        {overview.column}
        {truncation && !filterActive && (
          <div className="shrink-0 border-b border-[var(--color-border)] px-3 py-1.5">
            <PartNotice role="status" testId="runs-truncation" shown="Partial list:">
              {truncation.reason}. To see every run, {truncation.remedy}.
            </PartNotice>
          </div>
        )}
        {/* A failed "Load more" (or reload) kept the list as it was and said nothing, so the
            click looked ignored and the loaded page read as all there is. */}
        {error && !filterActive && (
          <p
            role="alert"
            className="shrink-0 border-b border-[var(--color-border)] bg-[var(--color-danger-tint)] px-3 py-1.5 text-[11px] font-mono text-[var(--color-status-failure)]"
          >
            Loading runs failed ({error}). The list shows what loaded before and may be
            partial or out of date.
          </p>
        )}
        <RunList
          visibleRuns={visibleRuns}
          loadedCount={runs.length}
          unread={filterActive && !filtered.result}
          totalApprox={filterActive ? (filtered.result?.matched ?? 0) : totalApprox}
          selected={selected}
          onSelect={r => openRun(r)}
          checkedIds={checkedIds}
          setCheckedIds={setCheckedIds}
          compareA={compareA}
          setCompareA={setCompareA}
          onCompareTo={onCompareTo}
          costMap={costMap}
          validationStates={validationStates}
          onValidate={handleValidate}
          onAction={(run, action) => setActionTarget({ run, action })}
          onShowSecrets={(r) => { openRun(r); setDetailView('secrets'); }}
          hasMore={filterActive ? false : hasMore}
          loadingMore={loadingMore}
          loadMore={loadMore}
          onAddToCart={ids => ids.forEach(id => cart.add('run', id))}
          inCart={id => cart.has('run', id)}
          revealRef={revealRef}
        />
      </aside>

      {/* Detail panel */}
      <RunInspector
        selected={selected}
        capsule={capsule}
        detailError={detailError}
        outsideFilter={outsideFilter}
        rest={rest}
        onClose={closeRun}
        runs={runs}
        isDistributed={isDistributed}
        detailView={detailView}
        setDetailView={setDetailView}
        replayResult={replayResult}
        secretsState={secretsState}
        childrenState={childrenState}
        forensicsState={forensicsState}
        onSelect={r => openRun(r)}
        onSelectId={id => openRun(
          [...(runs ?? []), ...(filtered.result?.items ?? [])].find(r => r.run_id === id) ?? stubRun(id),
        )}
        onAction={(run, action) => setActionTarget({ run, action })}
        onCompareTo={onCompareTo}
        onCompareReplay={onCompareReplay}
        selectedEventKey={eventParam}
        onSelectEvent={selectEvent}
        onInvestigate={onInvestigate}
        overview={overview.beside}
      />
      {overview.portal}

      {/* v0.46.0 parity panels — span both grid columns, below the runs table area */}
      <div className={`${selected ? 'max-lg:hidden ' : ''}min-w-0 lg:col-span-2 space-y-4`}>
        <CapsuleTreePanel runIds={visibleRuns.map(r => r.run_id)} />
        <RunSpoolLineagePanel runIds={visibleRuns.map(r => r.run_id)} />
        <ScanSecretsPanel runIds={visibleRuns.map(r => r.run_id)} />
      </div>

      <ConfirmDialog
        open={!!actionTarget && !!actionMeta}
        title={actionMeta?.title ?? ''}
        description={actionMeta?.description ?? ''}
        cliEquivalent={actionMeta?.cliEquivalent ?? ''}
        details={
          actionTarget?.action === 'export'
            ? (
              <ul className="list-disc pl-4 text-[var(--color-text-muted)]">
                <li>The server writes the .zip in its evidence directory and replaces a bundle already there under that name.</li>
                <li>It signs with its ed25519 evidence key, <code className="font-mono">$NOVAFABRIC_HOME/keys/signing_key.pem</code> (an older <code className="font-mono">local-key.pem</code> when only that one exists).</li>
                <li>If it has no signing key yet, one is created now and kept, also when the export is then refused. For production use, put your own deployment key there first.</li>
                <li>The CLI command creates no key: run <code className="font-mono">nova init</code> first.</li>
              </ul>
            )
            : null
        }
        confirmLabel={actionMeta?.confirmLabel ?? 'Confirm'}
        busy={actionBusy}
        onConfirm={onActionConfirm}
        onCancel={() => setActionTarget(null)}
      />
    </div>
  );
}

// Its own chunk: the run list does not pay for it.
const SessionsView = lazy(() => import('./runs/SessionsView'));

/** The Runs tab: the run list, or with `?sub=sessions` the sessions that group runs. */
export default function RunsTab(props: Omit<ComponentProps<typeof RunsView>, 'onShowSessions'>) {
  const [sub] = useUrlState('sub', '');
  const show = (next: 'sessions' | null) => {
    writeUrlParams({ sub: next, session: null, turn: null }, 'push');
    notifyUrlStateChanged();
    // The button pressed leaves with its view.
    document.getElementById('main-content')?.focus({ preventScroll: true });
  };
  if (sub !== 'sessions') return <RunsView {...props} onShowSessions={() => show('sessions')} />;
  return (
    <Suspense fallback={<Loading />}>
      <SessionsView refreshTick={props.refreshTick} onShowRuns={() => show(null)} />
    </Suspense>
  );
}
