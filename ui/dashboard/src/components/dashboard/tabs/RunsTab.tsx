/**
 * Runs tab — orchestrating shell over the `./runs/` split.
 *
 * The list, filters, inspector, replay panes, secret-scan panel, and parity
 * panels live in `./runs/` (one cohesive unit each); this file owns the
 * cross-cutting state (selection, detail fetches, action confirm flow) and
 * composition. Extracted verbatim from the former 2.1K-line monolith —
 * behavior frozen; same default export + props.
 */
import { useState, useEffect, useCallback, useMemo, useRef } from 'react';
import { api } from '../../../lib/api';
import type { RunSummary, FullCapsule } from '../../../lib/api';
import ConfirmDialog from '../ConfirmDialog';
import NotErasedNotice from '../../ui/NotErasedNotice';
import EvidenceCartPanel from '../EvidenceCartPanel';
import { useEvidenceCart } from '../../../lib/evidenceCart';
import { readFailureText } from '../../../lib/capabilityState';
import { FEATURE_CAPABILITY, isUnavailable, useCapabilityState } from '../../../lib/featureGate';
import { ErrorBox, Loading } from '../helpers';
import type { Tab } from '../Sidebar';
import type { DetailView, RunAction, RunSort, StatusFilter, ValidationState, ReplayResult } from './runs/types';
import { buildActionMeta, runActionFailureText } from './runs/actionMeta';
import { useRunSearch } from './runs/useRunSearch';
import { replayActionFlash } from './runs/replayOutcome';
import RunFilters from './runs/RunFilters';
import RunList from './runs/RunList';
import RunInspector, { type SecretsState, type ChildrenState, type ForensicsState } from './runs/RunInspector';
import { CapsuleTreePanel, RunSpoolLineagePanel, ScanSecretsPanel } from './runs/ParityPanels';
import FilterBar from './runs/FilterBar';
import AggregateStrip from './runs/AggregateStrip';
import { FailedRunsStrip } from './runs/FailurePanels';
import { useFilteredRuns } from './runs/useFilteredRuns';
import { useUrlState, URL_STATE_CHANGED } from '../../../lib/useUrlState';
import type { DiffPair } from '../../../lib/diffUrlState';
import { ignoreSingleKeyShortcut, isTypingTarget, modalDialogOpen } from '../../../lib/shortcuts';
import {
  classifyRunLookupError, parseRunParam, runLookupMessage,
  type InvestigationLinkContext, type InvestigationTarget,
} from '../../../lib/investigationContext';
import {
  LINKABLE_VIEWS, parseDate, parseScope, parseSort, parseStatus, parseView, type FilterScope,
} from './runs/viewState';

/** A run known only by id (deep link) until the list or detail fetch fills it in. */
function stubRun(run_id: string): RunSummary {
  return {
    run_id, status: null, created_at: null, finished_at: null, duration_ms: null,
    exit_code: null, model_call_count: 0, tool_call_count: 0, mutating_tool_count: 0,
    command: [], novafabric_version: null, capsule_path: '',
  };
}

export default function RunsTab({
  onFlash,
  refreshTick,
  onCountChange,
  onNavigate,
  onCompareTo,
  onCompareReplay,
  onInvestigate,
}: {
  onFlash: (tone: 'success' | 'error', text: string) => void;
  refreshTick: number;
  onCountChange?: (n: number) => void;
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
  const setSelected = useCallback((r: RunSummary | null) => {
    // An event key names a record of one capsule: a different run starts unselected.
    if (selectedIdRef.current !== (r?.run_id ?? null)) setEventParam('');
    selectedIdRef.current = r?.run_id ?? null;
    setSelectedState(r);
    setRunParam(r?.run_id ?? '');
  }, [setRunParam, setEventParam]);
  const [capsule, setCapsule] = useState<FullCapsule | null>(null);
  const [detailError, setDetailError] = useState<{ runId: string; message: string } | null>(null);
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
  const [rawSince, setSince] = useUrlState('since', '', { push: true });
  const [rawUntil, setUntil] = useUrlState('until', '', { push: true });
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
    runs, setRuns, error, totalApprox, hasMore, loadingMore, liveConnected, liveNotice,
    costMap, refresh, loadMore, truncation,
    liveTracker, capped, listMax,
  } = useRunSearch({
    search, statusFilter, since, until, refreshTick, onCountChange,
    selectedRunId: selected?.run_id ?? null,
  });

  const selectedId = selected?.run_id ?? null;
  useEffect(() => {
    if (!selectedId) { setCapsule(null); setDetailError(null); return; }
    let cancelled = false;
    setCapsule(null);
    setDetailError(null);
    // #255 — a hand-edited link can carry an ID no run can have: say so, and never ask the server.
    const param = parseRunParam(selectedId);
    if (param.state === 'malformed') {
      setDetailError({ runId: selectedId, message: runLookupMessage('malformed', param.reason) });
      return;
    }
    api.getRun(selectedId)
      .then(c => {
        if (cancelled) return;
        if (c.run_id !== selectedId) {
          setDetailError({ runId: selectedId, message: 'Run detail does not match the requested run ID.' });
          return;
        }
        setCapsule(c);
      })
      .catch(e => {
        if (cancelled) return;
        // 404 / 401 / 403 are named for what they are; the server's own message is kept.
        const failure = classifyRunLookupError(e);
        setDetailError({ runId: selectedId, message: runLookupMessage(failure.kind, failure.detail) });
      });
    return () => { cancelled = true; };
  }, [selectedId]);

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
        const closing = selected?.run_id;
        setSelected(null);
        // #280: the inspector that held focus is gone — give focus back to the run's row,
        // or to the main region when that row is not rendered (filtered or paged out).
        if (closing) {
          requestAnimationFrame(() => {
            if (document.activeElement && document.activeElement !== document.body) return;
            const rows = document.querySelectorAll<HTMLElement>('[data-run-row]');
            const row = Array.from(rows).find(el => el.dataset.runRow === closing);
            (row ?? document.getElementById('main-content'))?.focus();
          });
        }
        return;
      }
      // Ctrl/Cmd+K (palette) used to move the selection up as a side effect.
      if (ignoreSingleKeyShortcut(e)) return;
      if (e.key === 'j' || e.key === 'k') {
        const visible = visibleRuns;
        if (visible.length === 0) return;
        const idx = selected ? visible.findIndex(r => r.run_id === selected.run_id) : -1;
        const next = e.key === 'j' ? Math.min(idx + 1, visible.length - 1) : Math.max(idx - 1, 0);
        setSelected(visible[next]);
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
    api.getRedactionProof(runId)
      .then(proof => setSecretsState({ runId, proof, loading: false, error: null }))
      .catch(e => setSecretsState({ runId, proof: null, loading: false, error: readFailureText(e) }));
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [detailView, selected?.run_id, secretsReloadTick]);

  useEffect(() => {
    if (detailView !== 'children' || !selected) return;
    const runId = selected.run_id;
    if (childrenState?.runId === runId && !childrenState.loading) return;
    setChildrenState({ runId, loading: true, data: null, error: null });
    api.getRunChildren(runId)
      .then(r => setChildrenState({ runId, loading: false, data: r, error: null }))
      .catch(e => setChildrenState({ runId, loading: false, data: null, error: (e as Error).message }));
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
    api.getRunForensicsTimeline(runId)
      .then(data => setForensicsState({ runId, loading: false, data, error: null }))
      .catch(e => setForensicsState({ runId, loading: false, data: null, error: readFailureText(e) }));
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
        onFlash('success', `Redaction proof rewritten — ${res.findings_count} finding${res.findings_count === 1 ? '' : 's'}`);
      } else if (action === 'delete') {
        const { not_erased: left, residue } = await api.deleteRun(run.run_id);
        setRuns(prev => prev ? prev.filter(r => r.run_id !== run.run_id) : prev);
        if (selected?.run_id === run.run_id) {
          setSelected(null);
          setCapsule(null);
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

  const handleValidate = useCallback(async (runId: string) => {
    setValidationStates(prev => ({
      ...prev,
      [runId]: { runId, loading: true, result: null, error: null },
    }));
    try {
      const res = await api.validateRun(runId);
      setValidationStates(prev => ({
        ...prev,
        [runId]: { runId, loading: false, result: { valid: res.valid, errors: res.errors }, error: null },
      }));
    } catch (e) {
      setValidationStates(prev => ({
        ...prev,
        [runId]: { runId, loading: false, result: null, error: (e as Error).message },
      }));
    }
  }, []);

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

  if (error && runs === null) return <ErrorBox message={error} onRetry={refresh} />;
  if (runs === null) return <Loading />;

  const actionMeta = buildActionMeta(actionTarget);

  return (
    <div className="grid lg:grid-cols-[320px_1fr] gap-4 h-full">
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
      {/* Run list panel */}
      <aside className="rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-raised)] overflow-y-auto flex flex-col" style={{ maxHeight: 'calc(100vh - 3rem)' }}>
        <RunFilters
          visibleCount={visibleRuns.length}
          totalApprox={filterActive ? (filtered.result?.matched ?? 0) : totalApprox}
          liveConnected={liveConnected}
          liveNotice={liveNotice}
          liveTracker={liveTracker}
          listCap={{ max: listMax, capped }}
          onNavigate={onNavigate}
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
            onOpen={setSelected}
          />
        )}
        {truncation && !filterActive && (
          <p
            role="status"
            data-testid="runs-truncation"
            className="shrink-0 border-b border-[var(--color-border)] px-3 py-1.5 text-[11px] text-[var(--color-status-pending)]"
          >
            Partial list: {truncation.reason}. To see every run, {truncation.remedy}.
          </p>
        )}
        {/* A failed "Load more" (or reload) kept the list as it was and said nothing, so the
            click looked ignored and the loaded page read as all there is. */}
        {error && !filterActive && (
          <p
            role="alert"
            className="shrink-0 border-b border-[var(--color-border)] bg-[var(--color-danger-tint)] px-3 py-1.5 text-[11px] font-mono text-[var(--color-status-failure)]"
          >
            Loading runs failed ({error}). The list shows what loaded before and may be
            incomplete or out of date.
          </p>
        )}
        <RunList
          visibleRuns={visibleRuns}
          loadedCount={runs.length}
          totalApprox={filterActive ? (filtered.result?.matched ?? 0) : totalApprox}
          selected={selected}
          onSelect={setSelected}
          checkedIds={checkedIds}
          setCheckedIds={setCheckedIds}
          compareA={compareA}
          setCompareA={setCompareA}
          onCompareTo={onCompareTo}
          costMap={costMap}
          validationStates={validationStates}
          onValidate={handleValidate}
          onAction={(run, action) => setActionTarget({ run, action })}
          onShowSecrets={(r) => { setSelected(r); setDetailView('secrets'); }}
          hasMore={filterActive ? false : hasMore}
          loadingMore={loadingMore}
          loadMore={loadMore}
          onAddToCart={ids => ids.forEach(id => cart.add('run', id))}
          inCart={id => cart.has('run', id)}
        />
      </aside>

      {/* Detail panel */}
      <RunInspector
        selected={selected}
        // A palette jump can render before the detail-fetch effect clears the
        // previous result. Never expose another run's capsule or error in that frame.
        capsule={capsule?.run_id === selectedId ? capsule : null}
        detailError={detailError?.runId === selectedId ? detailError.message : null}
        runs={runs}
        isDistributed={isDistributed}
        detailView={detailView}
        setDetailView={setDetailView}
        replayResult={replayResult}
        secretsState={secretsState}
        childrenState={childrenState}
        forensicsState={forensicsState}
        onSelect={setSelected}
        onSelectId={id => setSelected(
          [...(runs ?? []), ...(filtered.result?.items ?? [])].find(r => r.run_id === id) ?? stubRun(id),
        )}
        onAction={(run, action) => setActionTarget({ run, action })}
        onCompareTo={onCompareTo}
        onCompareReplay={onCompareReplay}
        selectedEventKey={eventParam}
        onSelectEvent={setEventParam}
        onInvestigate={onInvestigate}
      />

      {/* v0.46.0 parity panels — span both grid columns, below the runs table area */}
      <div className="lg:col-span-2 space-y-4">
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
