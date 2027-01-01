/**
 * Registry tab — orchestrating shell over the `./registry/` split.
 *
 * Paging, the selected asset's detail, sparkline lazy-loading, and every lifecycle-action dialog's state
 * live in `./registry/` hooks; the table, panels, and dialogs are one file
 * each. This file owns the search/status filter, the suggestion-engine
 * fetches, and composition. Extracted verbatim from the former 1.6K-line
 * monolith — behavior frozen; same default export + props.
 */
import { useRetry } from '../../../lib/useRetry';
import { useState, useEffect, useMemo, useCallback } from 'react';
import { api } from '../../../lib/api';
import type { AssetSummary, RegistrationSuggestion } from '../../../lib/api';
import type { AssetRecord, EvalResult } from '../../../lib/fixtures';
import RegistryBrowser from '../../registry/RegistryBrowser';
import { Loading } from '../helpers';
import type { Tab } from '../Sidebar';
import { useUrlState } from '../../../lib/useUrlState';
import { useAssetsPage } from './registry/useAssetsPage';
import { useAssetDetail } from './registry/useAssetDetail';
import { useSparklineHistory } from './registry/useSparklineHistory';
import { useRegistryActions } from './registry/useRegistryActions';
import { nextStatusFor } from './registry/lifecycle';
import AssetList from './registry/AssetList';
import { SuggestionsBanner, SuggestionsEmptyState, SuggestRegisterPanel } from './registry/SuggestionsPanels';
import { ValidateSpecPanel, ReportPanel } from './registry/SpecPanels';
import {
  RegisterDialog, EvalDialog, PromoteDialog, RollbackDialog, UnregisterDialog,
} from './registry/LifecycleDialogs';
import CompareVersionsDialog from './registry/CompareVersionsDialog';
import ApprovalsDialog from './registry/ApprovalsDialog';
import SuggestionDraftDialog from './registry/SuggestionDraftDialog';
import { FIELD_EDGE } from '../../../lib/fieldClass';
import ActionGateNote, { useActionAvailability } from '../../ui/ActionGateNote';
import LoadError from '../../ui/LoadError';
import { FEATURE_CAPABILITY } from '../../../lib/featureGate';

/** A stored `score_json` value: a number, or an object with a numeric `score`. */
function parseScore(raw: unknown): number | null {
  try {
    const parsed: unknown = typeof raw === 'string' ? JSON.parse(raw) : raw;
    if (typeof parsed === 'number') return parsed;
    if (parsed && typeof parsed === 'object' && 'score' in parsed) {
      return typeof parsed.score === 'number' ? parsed.score : null;
    }
  } catch { /* not JSON: no score */ }
  return null;
}

export default function RegistryTab({
  onFlash,
  refreshTick,
  onCountChange,
  onNavigate,
}: {
  onFlash: (tone: 'success' | 'error', text: string) => void;
  refreshTick: number;
  onCountChange?: (n: number | undefined) => void;
  onNavigate?: (tab: Tab) => void;
}) {
  const [search, setSearch] = useState('');
  const [statusFilter, setStatusFilter] = useState<
    'all' | 'development' | 'validated' | 'pending_approval' | 'staging' | 'production' | 'archived'
  >('all');

  // Offset-paged asset list.
  const {
    assets, revision, error, totalAssets, hasMore, loadingMore,
    refresh, loadMore, selectedIds, setSelectedIds,
    capped,
  } = useAssetsPage({ refreshTick, onCountChange });

  // Detail is read for the asset the browser shows, not for every listed one.
  const [inspected, setInspected] = useState<{ name: string; version: string } | null>(null);
  const inspect = useCallback((name: string, version: string) => setInspected({ name, version }), []);
  const inspectedId = assets?.find(a => a.name === inspected?.name && a.version === inspected?.version)?.id ?? null;
  const { detail, error: detailError } = useAssetDetail(inspectedId, revision);

  // `?asset=<id>` (the command palette) selects that asset once, loading pages until it is listed.
  const [assetParam, setAssetParam] = useUrlState('asset', '');
  const asked = assetParam ? assets?.find(a => a.id === assetParam) : undefined;
  useEffect(() => {
    if (!assetParam) return;
    // A search or status filter left applied must not hide it.
    setSearch('');
    setStatusFilter('all');
  }, [assetParam]);
  useEffect(() => {
    if (!assetParam || !assets || error) return;
    if (asked) {
      if (inspected?.name === asked.name && inspected.version === asked.version) setAssetParam('');
    } else if (hasMore) {
      if (!loadingMore) void loadMore();
    } else {
      onFlash('error', `Asset ${assetParam} is not in the loaded registry list.`);
      setAssetParam('');
    }
  }, [assetParam, assets, asked, inspected, error, hasMore, loadingMore, loadMore, onFlash, setAssetParam]);

  // Lazy sparkline history via IntersectionObserver.
  const { sparklineHistory, sparklineErrors, rowRefCallback, refetch: refetchSparkline } = useSparklineHistory();

  // C-2 — suggestion engine (empty-state list + register-modal quick-picks)
  const [suggestions, setSuggestions] = useState<RegistrationSuggestion[] | null>(null);
  // Set when the read failed: `suggestions` is then null, so it never reads as "none".
  const [suggestionsError, setSuggestionsError] = useState<string | null>(null);
  const [suggestionDraftOpen, setSuggestionDraftOpen] = useState<RegistrationSuggestion | null>(null);
  const [suggestionRegisterBusy, setSuggestionRegisterBusy] = useState(false);
  const registerGate = useActionAvailability(FEATURE_CAPABILITY.assetRegister);
  // Quick-pick suggestions shown inside the Register dialog
  const [registerSuggestions, setRegisterSuggestions] = useState<RegistrationSuggestion[]>([]);
  const [registerSuggestionsError, setRegisterSuggestionsError] = useState<string | null>(null);
  const registerRetry = useRetry();

  const loadSuggestions = useCallback(() => {
    api.getSuggestions(10)
      .then((r) => { setSuggestions(r.suggestions); setSuggestionsError(null); })
      .catch((e) => { setSuggestions(null); setSuggestionsError((e as Error).message); });
  }, []);

  // Fetch suggestions whenever assets list changes
  useEffect(() => {
    if (assets === null) return;
    loadSuggestions();
  }, [assets, loadSuggestions]);

  // Build a map of assetName → sorted versions (from all assets, not just visible).
  // Computed here (before early returns) so the action callbacks can reference it.
  const versionsByName = (assets ?? []).reduce<Record<string, string[]>>((acc, a) => {
    if (!acc[a.name]) acc[a.name] = [];
    if (!acc[a.name].includes(a.version)) acc[a.name].push(a.version);
    return acc;
  }, Object.create(null)); // a name may be "constructor" or "__proto__"

  // Dialog state + confirm handlers for every lifecycle action.
  const actions = useRegistryActions({
    assets, versionsByName, onFlash, refresh, selectedIds, setSelectedIds, refetchSparkline,
  });

  // Fetch quick-pick suggestions each time the register modal opens
  const { registerOpen } = actions;
  useEffect(() => {
    if (!registerOpen) { setRegisterSuggestions([]); return; }
    setRegisterSuggestionsError(null);
    api.getSuggestions(8)
      .then((r) => setRegisterSuggestions(r.suggestions))
      .catch((e) => { setRegisterSuggestions([]); setRegisterSuggestionsError((e as Error).message); })
      .finally(registerRetry.settled);
  }, [registerOpen, registerRetry.attempt, registerRetry.settled]);

  const onSuggestionRegister = useCallback(async (yaml: string) => {
    setSuggestionRegisterBusy(true);
    try {
      const res = await api.registerAsset(yaml);
      onFlash('success', `Registered ${res.asset.name}@${res.asset.version}`);
      setSuggestionDraftOpen(null);
      await refresh();
    } catch (e) {
      onFlash('error', `Register failed: ${(e as Error).message}`);
    } finally { setSuggestionRegisterBusy(false); }
  }, [onFlash, refresh]);

  const visibleAssetsMemo = useMemo(() => {
    if (!assets) return [];
    return assets.filter(a => {
      if (statusFilter !== 'all' && a.status !== statusFilter) return false;
      const q = search.trim().toLowerCase();
      if (!q) return true;
      return a.name.toLowerCase().includes(q) || a.asset_type.toLowerCase().includes(q) || a.version.toLowerCase().includes(q);
    });
  }, [assets, statusFilter, search]);

  if (error && !assets) return <LoadError variant="bordered" what="the registry" error={error} onRetry={refresh} />;
  if (!assets) return <Loading />;

  // After early returns, assets is non-null — use the memo-computed list
  const visibleAssets = visibleAssetsMemo;

  // The toolbar count comes from the list; it is left out if any row lacks it.
  const evalTotal = assets.every(a => a.eval_results_total !== undefined)
    ? assets.reduce((n, a) => n + (a.eval_results_total ?? 0), 0)
    : null;

  const adapted: AssetRecord[] = visibleAssets.map(a => {
    let spec: Record<string, unknown> = {};
    if (a.id === detail?.id && detail.spec_json) {
      try { spec = JSON.parse(detail.spec_json as string); } catch { /* ignore malformed JSON */ }
    }
    return {
      name: a.name,
      version: a.version,
      asset_type: a.asset_type as AssetRecord['asset_type'],
      status: (a.status === 'production' || a.status === 'promoted' ? 'promoted' : 'development'),
      recorded_status: a.status,
      description: (spec.description as string) ?? '',
      spec,
    };
  });

  const evalResults: EvalResult[] = inspected && detail
    ? (detail.eval_results ?? []).map(e => ({
        asset: `${inspected.name}@${inspected.version}`,
        suite: e.suite_name,
        passed: e.passed,
        score: parseScore(e.score),
      }))
    : [];
  const detailStatus = {
    asset: inspected ? `${inspected.name}@${inspected.version}` : '',
    state: detailError !== null ? 'error' as const : detail ? 'ready' as const : 'loading' as const,
    error: detailError ?? undefined,
  };

  const onPromoteOpen = (a: AssetSummary) => {
    actions.setPromoteTarget(a);
    actions.setPromoteTo(nextStatusFor(a.status));
    actions.setPromoteError(null);
  };

  return (
    <div className="space-y-4">
      <h2 className="sr-only">Registered assets</h2>
      {/* Toolbar */}
      <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-[var(--color-text-muted)]">
        <span>
          {visibleAssets.length}{visibleAssets.length !== assets.length ? ` / ${assets.length}` : ''} asset{visibleAssets.length === 1 ? '' : 's'}{evalTotal !== null && ` · ${evalTotal} eval result${evalTotal === 1 ? '' : 's'}`}
        </span>
        <div className="flex items-center gap-2">
          <button
            onClick={() => actions.setRegisterOpen(true)}
            disabled={!registerGate.enabled}
            className="px-3 py-1.5 rounded-md text-xs font-medium border border-[var(--color-border)] hover:border-[var(--color-border-strong)] bg-[var(--color-bg-raised)] hover:bg-[var(--color-bg)] text-[var(--color-text)] disabled:opacity-40 disabled:cursor-not-allowed"
          >
            + Register asset
          </button>
          {onNavigate && (
            <button
              onClick={() => onNavigate('commands')}
              className="text-[10px] text-[var(--color-accent)] hover:underline"
            >
              ⎘ Register via CLI
            </button>
          )}
        </div>
      </div>
      <ActionGateNote availability={registerGate} />
      <div className="flex items-center gap-2">
        <input
          aria-label="Search assets by name, type or version"
          type="search"
          value={search}
          onChange={e => setSearch(e.target.value)}
          placeholder="Search name, type, version…"
          className={`${FIELD_EDGE} min-w-0 flex-1 text-xs rounded bg-[var(--color-bg-sunken)] px-2 py-1.5 font-mono focus:outline-none`}
        />
        <select
          aria-label="Filter by status"
          value={statusFilter}
          onChange={e => setStatusFilter(e.target.value as typeof statusFilter)}
          className={`${FIELD_EDGE} rounded bg-[var(--color-bg-sunken)] px-1.5 py-1.5 font-mono text-xs`}
        >
          <option value="all">all status</option>
          <option value="development">development</option>
          <option value="validated">validated</option>
          <option value="pending_approval">pending_approval</option>
          <option value="staging">staging</option>
          <option value="production">production</option>
          <option value="archived">archived</option>
        </select>
      </div>

      {adapted.length === 0 ? (
        <SuggestionsEmptyState
          suggestions={suggestions}
          error={suggestionsError}
          onDraftOpen={setSuggestionDraftOpen}
          onRegisterOpen={() => actions.setRegisterOpen(true)}
        />
      ) : (
        <>
          <RegistryBrowser
            assets={adapted}
            evalResults={evalResults}
            detailStatus={detailStatus}
            onSelectionChange={inspect}
            requested={asked}
          />
          {suggestions !== null && suggestions.length > 0 && (
            <SuggestionsBanner
              suggestions={suggestions}
              onDraftOpen={setSuggestionDraftOpen}
            />
          )}
        </>
      )}

      <AssetList
        visibleAssets={visibleAssets}
        loadedCount={assets.length}
        totalAssets={totalAssets}
        selectedIds={selectedIds}
        setSelectedIds={setSelectedIds}
        sparklineHistory={sparklineHistory}
        sparklineErrors={sparklineErrors}
        onRetrySparkline={refetchSparkline}
        rowRefCallback={rowRefCallback}
        versionsByName={versionsByName}
        onEval={actions.setEvalTarget}
        onPromote={onPromoteOpen}
        onCompareOpen={actions.onCompareOpen}
        onRollback={actions.onRollbackOpen}
        onApprovalOpen={actions.onApprovalOpen}
        onUnregister={(a) => { actions.setUnregisterTarget(a); actions.setUnregisterForce(false); }}
        bulkBusy={actions.bulkBusy}
        onBulkPromote={actions.onBulkPromote}
        hasMore={hasMore}
        loadingMore={loadingMore}
        loadMore={loadMore}
        capped={capped}
      />

      {/* Dialogs */}
      <RegisterDialog
        open={actions.registerOpen}
        yaml={actions.registerYaml}
        setYaml={actions.setRegisterYaml}
        suggestions={registerSuggestions}
        suggestionsError={registerSuggestionsError}
        retryingSuggestions={registerRetry.retrying}
        onRetrySuggestions={registerRetry.retry}
        busy={actions.registerBusy}
        onConfirm={actions.onRegisterConfirm}
        onCancel={() => actions.setRegisterOpen(false)}
      />

      <EvalDialog
        target={actions.evalTarget}
        history={actions.evalHistory}
        historyLoading={actions.evalHistoryLoading}
        historyError={actions.evalHistoryError}
        busy={actions.evalBusy}
        onConfirm={actions.onEvalConfirm}
        onCancel={() => actions.setEvalTarget(null)}
      />

      {/* Compare versions dialog (DC-6) */}
      {actions.compareAssetName !== null && (
        <CompareVersionsDialog
          assetName={actions.compareAssetName}
          versions={versionsByName[actions.compareAssetName] ?? []}
          fromVersion={actions.compareFromVersion}
          setFromVersion={actions.setCompareFromVersion}
          toVersion={actions.compareToVersion}
          setToVersion={actions.setCompareToVersion}
          busy={actions.compareBusy}
          result={actions.compareResult}
          setResult={actions.setCompareResult}
          error={actions.compareError}
          setError={actions.setCompareError}
          onSubmit={actions.onCompareSubmit}
          onClose={() => { actions.setCompareAssetName(null); actions.setCompareResult(null); actions.setCompareError(null); }}
        />
      )}

      {/* Validate spec panel */}
      <ValidateSpecPanel onFlash={onFlash} />

      {/* Suggest register panel */}
      <SuggestRegisterPanel
        suggestions={suggestions}
        error={suggestionsError}
        onRefresh={loadSuggestions}
      />

      {/* Asset report panel */}
      <ReportPanel onFlash={onFlash} />

      {/* C-2 — Draft spec review modal */}
      {suggestionDraftOpen !== null && (
        <SuggestionDraftDialog
          suggestion={suggestionDraftOpen}
          busy={suggestionRegisterBusy}
          onRegister={(yaml) => void onSuggestionRegister(yaml)}
          onClose={() => setSuggestionDraftOpen(null)}
        />
      )}

      {/* DD-3: Rollback dialog */}
      <RollbackDialog
        target={actions.rollbackTarget}
        reason={actions.rollbackReason}
        setReason={actions.setRollbackReason}
        error={actions.rollbackError}
        versions={actions.rollbackVersions}
        toVersion={actions.rollbackTo}
        setToVersion={actions.setRollbackTo}
        busy={actions.rollbackBusy}
        onConfirm={actions.onRollbackConfirm}
        onCancel={() => actions.onRollbackOpen(null)}
      />

      {/* v0.20.0: Unregister dialog */}
      <UnregisterDialog
        target={actions.unregisterTarget}
        force={actions.unregisterForce}
        setForce={actions.setUnregisterForce}
        busy={actions.unregisterBusy}
        onConfirm={actions.onUnregisterConfirm}
        onCancel={() => { actions.setUnregisterTarget(null); actions.setUnregisterForce(false); }}
      />

      {/* DD-4: Approvals modal */}
      {actions.approvalAsset !== null && actions.approvalsSupported && (
        <ApprovalsDialog
          asset={actions.approvalAsset}
          approvals={actions.approvals}
          cutFrom={actions.approvalsCutFrom}
          required={actions.approvalsRequired}
          loading={actions.approvalsLoading}
          error={actions.approvalsError}
          role={actions.approveRole}
          setRole={actions.setApproveRole}
          note={actions.approveNote}
          setNote={actions.setApproveNote}
          busy={actions.approveBusy}
          onSubmit={actions.onApproveSubmit}
          onClose={() => { actions.setApprovalAsset(null); actions.setApproveNote(''); }}
        />
      )}

      <PromoteDialog
        target={actions.promoteTarget}
        promoteTo={actions.promoteTo}
        setPromoteTo={actions.setPromoteTo}
        force={actions.promoteForce}
        setForce={actions.setPromoteForce}
        busy={actions.promoteBusy}
        error={actions.promoteError}
        setError={actions.setPromoteError}
        onConfirm={actions.onPromoteConfirm}
        onCancel={() => { actions.setPromoteTarget(null); actions.setPromoteForce(false); actions.setPromoteError(null); }}
      />
    </div>
  );
}
