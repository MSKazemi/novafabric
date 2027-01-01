import { useState, useEffect, useCallback, useRef } from 'react';
import { useRetry } from '../../../lib/useRetry';
import { clsx } from 'clsx';
import { api, getConnection, signInRefused, type CostAggregate, type RunSummary } from '../../../lib/api';
import { isRefusal } from '../../../lib/freshness';
import { HEALTH_LIMIT } from '../../../lib/metricLimits';
import { useAnswerOrder, useOutage } from '../../../lib/useOutage';
import { authedFetch } from '../../../lib/authedFetch';
import { isValidRunId } from '../../../lib/investigationContext';
import { RESUME_KEY } from '../../../lib/signOutMemory';
import { relativeTime } from '../../../lib/time';
import { usePolling } from '../../../lib/usePolling';
import type { Tab } from '../Sidebar';
import { ALL_TABS } from '../../../lib/tabRegistry';
import { FEATURE_CAPABILITY, isUnavailable, unavailableProps, useCapabilityStale, useCapabilityState } from '../../../lib/featureGate';
import FeatureUnavailable from '../../ui/FeatureUnavailable';
import CaptureGapNotice, { type CaptureGapCounts } from '../../ui/CaptureGapNotice';
import { LoadFailedNotice } from '../../ui/SuggestionsNotice';
import StatusMark, { type StatusTone } from '../../ui/primitives/StatusMark';
import { toneFor } from '../../ui/primitives/StatusPill';
import { VIEW_HEADING_ID } from '../../../lib/layout';
import { Loading } from '../helpers';
import EmptyState from '../../ui/EmptyState';

// ── System Health types ───────────────────────────────────────────────

interface SystemHealth {
  backend_type: 'sqlite' | 'postgres';
  db_path: string;
  keystore_ok: boolean;
  opa_available: boolean;
  novaseal_configured: boolean;
  schema_version: string;
}

// ── Types ─────────────────────────────────────────────────────────────

interface ResumeItem {
  tab: Tab;
  label: string;
  meta: string;
  icon: string;
  ts?: string;
}

interface HomeCounts {
  /** `null` when the server refused the run aggregate (ADR-0234 D2). */
  totalRuns: number | null;
  failedRuns: number | null;
  passedRuns: number | null;
  /** #273: the server's store-wide count; `null` when it sent none (older server). */
  incompleteRuns: number | null;
  runsRefusal: string | null;
  totalAssets: number;
  pendingEval: number;
  productionAssets: number;
}

// ── localStorage helpers ──────────────────────────────────────────────

/** An entry this console can show and open. */
function isResumeItem(value: unknown): value is ResumeItem {
  if (typeof value !== 'object' || value === null) return false;
  const { tab, label, meta, icon, ts } = value as Partial<Record<keyof ResumeItem, unknown>>;
  return (ALL_TABS as readonly unknown[]).includes(tab)
    && [label, meta, icon].every((text) => typeof text === 'string')
    && (ts === undefined || typeof ts === 'string');
}

// Another console version may have written the list (an upgrade, or a rollback):
// what this one cannot read is left out, never rendered.
function readResume(): ResumeItem[] {
  try {
    const stored: unknown = JSON.parse(localStorage.getItem(RESUME_KEY) ?? '[]');
    return Array.isArray(stored) ? stored.filter(isResumeItem) : [];
  } catch { return []; }
}

export function writeResumeItem(item: ResumeItem): void {
  try {
    const existing = readResume().filter((r) => r.tab !== item.tab || r.label !== item.label);
    const updated = [{ ...item, ts: new Date().toISOString() }, ...existing].slice(0, 3);
    localStorage.setItem(RESUME_KEY, JSON.stringify(updated));
  } catch { /* ignore */ }
}

// ── Return to the run that was opened ─────────────────────────────────

/** `history.state` key: the run opened from the Home entry, so Back can focus its button. */
const HOME_RUN_STATE_KEY = 'novafabricHomeRun';

function historyState(): Record<string, unknown> {
  const state: unknown = window.history.state;
  return state && typeof state === 'object' ? (state as Record<string, unknown>) : {};
}

function readReturnRun(): string | null {
  const value = historyState()[HOME_RUN_STATE_KEY];
  return typeof value === 'string' ? value : null;
}

/** Note in the current entry which run is about to be opened; null removes the note. */
function writeReturnRun(runId: string | null): void {
  const { [HOME_RUN_STATE_KEY]: previous, ...rest } = historyState();
  if (runId === null && previous === undefined) return;
  window.history.replaceState(
    runId === null ? rest : { ...rest, [HOME_RUN_STATE_KEY]: runId }, '', window.location.href,
  );
}

/** Focus is nowhere the user chose: on the page, on the main region or view heading, or on a removed element. */
function focusIsFree(): boolean {
  const active = document.activeElement;
  return !active || active === document.body || !active.isConnected
    || active.id === 'main-content' || active.id === VIEW_HEADING_ID;
}

// ── Sub-components ────────────────────────────────────────────────────

/** After a failed refresh, what is shown is from an earlier answer: say so, on every count. */
const lastKnown = (label: string, stale: boolean) => (stale ? `${label} (last known)` : label);

function StatusPill({ ok, label, onOpen, stale = false }: { ok: boolean; label: string; onOpen?: () => void; stale?: boolean }) {
  const look = 'flex items-center gap-1.5 text-[11px] text-[var(--color-text-faint)]';
  const mark = (
    <span className={clsx(
      'w-1.5 h-1.5 rounded-full shrink-0',
      // Nothing old is shown as good: a zero from an earlier answer may not be one now.
      !ok ? 'bg-[var(--color-status-failure)]'
        : stale ? 'bg-[var(--color-text-faint)]' : 'bg-[var(--color-status-success)]',
    )} aria-hidden="true" />
  );
  const text = lastKnown(label, stale);
  if (!onOpen) return <span className={look}>{mark}{text}</span>;
  return (
    <button type="button" onClick={onOpen} className={clsx(look, 'min-h-6 underline underline-offset-2 rounded-sm')}>
      {mark}{text}
    </button>
  );
}

function JourneyCard({
  icon, title, description, stats, cta, onClick,
  accentClass,
}: {
  icon: string;
  title: string;
  description: string;
  stats: Array<{ value: number | string; label: string; tone?: 'normal' | 'failure' | 'success' | 'pending' }>;
  cta: string;
  onClick: () => void;
  accentClass: string;
}) {
  const toneClass: Record<string, string> = {
    normal: 'text-[var(--color-text)]',
    failure: 'text-[var(--color-status-failure)]',
    success: 'text-[var(--color-status-success)]',
    pending: 'text-[var(--color-status-pending)]',
  };
  return (
    <button
      onClick={onClick}
      className="flex flex-col text-left rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-raised)] p-4 hover:border-[var(--color-accent)] transition-colors group relative overflow-hidden"
    >
      <span aria-hidden="true" className={clsx('absolute top-0 left-0 right-0 h-0.5', accentClass)} />
      <div className="text-xl mb-2">{icon}</div>
      <h2 className="text-sm font-semibold text-[var(--color-text)] mb-1">{title}</h2>
      <p className="text-xs text-[var(--color-text-faint)] leading-relaxed mb-3">{description}</p>
      <div className="flex flex-wrap gap-x-4 gap-y-2 pt-3 border-t border-[var(--color-border)]">
        {stats.map((s) => (
          <div key={s.label}>
            <div className={clsx('text-base font-bold tabular-nums', toneClass[s.tone ?? 'normal'])}>
              {s.value}
            </div>
            <div className="text-[10px] text-[var(--color-text-faint)]">{s.label}</div>
          </div>
        ))}
      </div>
      <div className="mt-2 text-[11px] text-[var(--color-accent)] group-hover:underline">
        → {cta}
      </div>
    </button>
  );
}

const STATUS_CHIP: Record<StatusTone, string> = {
  success: 'bg-[var(--color-success-tint)] text-[var(--color-status-success)]',
  failure: 'bg-[var(--color-danger-tint)] text-[var(--color-status-failure)]',
  pending: 'bg-[var(--color-pending-tint)] text-[var(--color-status-pending)]',
  neutral: 'bg-[var(--color-faint-tint)] text-[var(--color-text-faint)]',
};

function ActivityRow({ run, onOpen }: { run: RunSummary; onOpen?: (runId: string) => void }) {
  // #273: a capture that stopped part way is not a success, whatever status it recorded.
  const incomplete = run.capture_incomplete === true;
  const tone = incomplete ? 'pending' : toneFor(run.status);
  const relTime = run.created_at
    ? (() => {
        const ms = Date.now() - new Date(run.created_at).getTime();
        const min = Math.floor(ms / 60000);
        if (min < 1) return 'just now';
        if (min < 60) return `${min} min ago`;
        return `${Math.floor(min / 60)} hr ago`;
      })()
    : '—';

  return (
    <div className="flex items-center gap-2.5 px-4 py-2.5 border-b border-[var(--color-border)] last:border-0 text-xs">
      <StatusMark tone={tone} />
      <span className="flex-1 min-w-0 font-mono text-[var(--color-text-muted)] truncate" title={run.command.join(' ')}>
        {run.command.join(' ')}
      </span>
      <span className="shrink-0 text-[var(--color-text-faint)]">{relTime}</span>
      <span className={clsx(
        'shrink-0 text-[9px] uppercase tracking-wider px-1.5 py-px rounded',
        STATUS_CHIP[tone],
      )} title={incomplete ? `Capture incomplete; recorded status: ${run.status ?? 'none'}` : undefined}>
        {incomplete ? 'capture incomplete' : (run.status ?? '—')}
      </span>
      {onOpen && (isValidRunId(run.run_id) ? (
        // Named by the run ID, never the command: commands can repeat and can hold secrets.
        <button
          type="button"
          data-open-run={run.run_id}
          aria-label={`Open run ${run.run_id}, ${incomplete ? 'capture incomplete' : (run.status ?? 'status unknown')}`}
          onClick={() => onOpen(run.run_id)}
          className="shrink-0 min-h-6 px-2 rounded border border-[var(--color-border)] text-[10px] text-[var(--color-accent)] hover:border-[var(--color-accent)] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--color-accent)]"
        >
          Open
        </button>
      ) : (
        <span className="shrink-0 text-[10px] text-[var(--color-text-faint)]">no usable run ID</span>
      ))}
    </div>
  );
}

// ── System Health Card ────────────────────────────────────────────────

function SystemHealthCard({ health, error, retrying, onRetry }: {
  health: SystemHealth | null;
  error: string | null;
  retrying: boolean;
  onRetry: () => void;
}) {
  const hasAmber = health !== null && (!health.opa_available || !health.novaseal_configured);
  const borderClass = hasAmber
    ? 'border-[color-mix(in_oklab,var(--color-status-pending)_35%,var(--color-border))]'
    : 'border-[var(--color-border)]';

  return (
    <div className={clsx('rounded-lg border bg-[var(--color-bg-raised)] overflow-hidden', borderClass)}>
      <div className="px-4 py-2.5 border-b border-[var(--color-border)] flex items-center justify-between">
        <h2 className="text-xs font-semibold text-[var(--color-text-muted)]">System Health</h2>
        {health && <span className="text-[10px] font-mono text-[var(--color-text-faint)]">schema {health.schema_version}</span>}
      </div>
      <div className={health ? 'px-4 py-3 space-y-2' : 'px-4 py-4 text-xs text-[var(--color-text-faint)]'}>
        {/* Stays in place when the detail arrives, so that it can say how a retry ended. */}
        <LoadFailedNotice
          what="system health"
          effect="The state of the key store, OPA and NovaSeal is unknown."
          error={health ? null : error}
          retrying={retrying}
          onRetry={onRetry}
        />
        {health ? <SystemHealthDetail health={health} /> : error === null && 'Loading…'}
      </div>
    </div>
  );
}

function SystemHealthDetail({ health }: { health: SystemHealth }) {
  const truncatedPath = health.db_path.length > 40
    ? `…${health.db_path.slice(-40)}`
    : health.db_path;

  return (
    <>
      {/* Backend + DB path row */}
      <div className="flex items-center gap-3 flex-wrap">
        <div className="flex items-center gap-1.5">
          <span className="text-[10px] text-[var(--color-text-faint)]">Backend:</span>
          <span className="text-[10px] font-mono font-medium text-[var(--color-text)]">{health.backend_type}</span>
        </div>
        <div className="flex items-center gap-1.5 min-w-0">
          <span className="text-[10px] text-[var(--color-text-faint)]">DB:</span>
          <span className="text-[10px] font-mono text-[var(--color-text-muted)] truncate" title={health.db_path}>{truncatedPath}</span>
        </div>
      </div>

      {/* Status row */}
      <div className="flex flex-wrap gap-3">
        {/* Key store */}
        <div className="flex items-center gap-1.5">
          <span className={clsx(
            'w-1.5 h-1.5 rounded-full shrink-0',
            health.keystore_ok ? 'bg-[var(--color-status-success)]' : 'bg-[var(--color-status-failure)]',
          )} aria-hidden="true" />
          <span className="text-[10px] text-[var(--color-text-faint)]">
            Key store: {health.keystore_ok ? 'found' : 'not found'}
          </span>
        </div>

        {/* OPA — amber if missing (optional) */}
        <div className="flex items-center gap-1.5">
          <span className={clsx(
            'w-1.5 h-1.5 rounded-full shrink-0',
            health.opa_available ? 'bg-[var(--color-status-success)]' : 'bg-[var(--color-status-pending)]',
          )} aria-hidden="true" />
          <span className={clsx(
            'text-[10px]',
            health.opa_available ? 'text-[var(--color-text-faint)]' : 'text-[var(--color-status-pending)]',
          )}>
            OPA: {health.opa_available ? 'found' : 'not found'}
          </span>
        </div>

        {/* NovaSeal — amber if not configured (optional) */}
        <div className="flex items-center gap-1.5">
          <span className={clsx(
            'w-1.5 h-1.5 rounded-full shrink-0',
            health.novaseal_configured ? 'bg-[var(--color-status-success)]' : 'bg-[var(--color-status-pending)]',
          )} aria-hidden="true" />
          <span className={clsx(
            'text-[10px]',
            health.novaseal_configured ? 'text-[var(--color-text-faint)]' : 'text-[var(--color-status-pending)]',
          )}>
            NovaSeal: {health.novaseal_configured ? 'configured' : 'not configured'}
          </span>
        </div>
      </div>

      <p className="text-[10px] text-[var(--color-text-faint)]">{HEALTH_LIMIT}</p>

      {/* Hint */}
      <p className="text-[9px] text-[var(--color-text-faint)] font-mono pt-1">
        Run <code className="px-1 py-px rounded bg-[var(--color-bg-sunken)] border border-[var(--color-border)]">nova doctor</code> for full diagnostics
      </p>
    </>
  );
}

// ── Staleness helpers ─────────────────────────────────────────────────

const STALE_MS = 24 * 60 * 60 * 1000;
const isStale = (ts: string | undefined) => ts ? Date.now() - new Date(ts).getTime() > STALE_MS : false;

// ── Main component ────────────────────────────────────────────────────

export default function HomeTab({ onNavigate, onOpenRun, serverReachable = true }: {
  onNavigate: (tab: Tab) => void;
  /** Open exactly this run. Without it the recent rows are plain text. */
  onOpenRun?: (runId: string) => void;
  serverReachable?: boolean;
}) {
  const [counts, setCounts] = useState<HomeCounts | null>(null);
  const [recentRuns, setRecentRuns] = useState<RunSummary[]>([]);
  const [resumeItems] = useState<ResumeItem[]>(readResume);
  const [error, setError] = useState<string | null>(null);
  const [evidenceCount, setEvidenceCount] = useState<{ total: number; verified: number; examined: number } | null>(null);
  const [systemHealth, setSystemHealth] = useState<SystemHealth | null>(null);
  // Why each one-time read failed. A dash, a missing card or an endless "Loading…" says nothing.
  const [evidenceError, setEvidenceError] = useState<string | null>(null);
  const [costError, setCostError] = useState<string | null>(null);
  const [healthError, setHealthError] = useState<string | null>(null);
  const evidenceRead = useRetry();
  const costRead = useRetry();
  const healthRead = useRetry();
  const [costSummary, setCostSummary] = useState<{ cost_usd: number | null; calls: number | null; available: boolean; refusal: string | null; costAtLeast: boolean; callsAtLeast: boolean; unchecked: boolean; gaps: CaptureGapCounts } | null>(null);

  // The run whose button should have the focus: the one opened before Back, or
  // the one focused when a refresh replaces the list.
  const returnTo = useRef<string | null>(readReturnRun());
  const activityRef = useRef<HTMLDivElement>(null);
  const activityHeadingRef = useRef<HTMLHeadingElement>(null);

  const inOrder = useAnswerOrder();
  // After an outage the server may be a new process that knows no sign-in from before: ask
  // that first, so a background read is not what ends the sign-in.
  const outage = useOutage(serverReachable, () => {
    void signInRefused().then((refused) => {
      if (refused) return;
      healthRead.again();
      evidenceRead.again();
      costRead.again();
      void load();
    });
  });
  const { answered } = outage;
  const load = useCallback(async () => {
    const take = inOrder();
    // The error stays until a request is answered: a retry in flight proves nothing.
    try {
      const [statsRes, runsRes] = await Promise.all([
        api.getStats(),
        api.listRuns({ limit: 10 }),
      ]);
      if (!take()) return;
      setError(null);
      answered();
      const focused = (document.activeElement as HTMLElement | null)?.dataset.openRun;
      if (focused !== undefined) returnTo.current = focused;
      setCounts({
        totalRuns: statsRes.run_count,
        failedRuns: statsRes.failed_run_count,
        passedRuns: statsRes.passed_run_count,
        incompleteRuns: typeof statsRes.incomplete_run_count === 'number' ? statsRes.incomplete_run_count : null,
        runsRefusal: statsRes.aggregate && !statsRes.aggregate.computable
          ? `${statsRes.aggregate.reason ?? 'run counts unavailable'} — ${statsRes.aggregate.remedy ?? ''}`
          : null,
        totalAssets: statsRes.asset_count,
        pendingEval: statsRes.pending_eval_count,
        productionAssets: statsRes.production_asset_count,
      });
      setRecentRuns(runsRes.runs);
    } catch (e) {
      if (!take()) return;
      // A refusal (401, 403): what was shown before may no longer be read, so it goes.
      if (isRefusal(e)) {
        setCounts(null);
        setRecentRuns([]);
      }
      setError(e instanceof Error ? e.message : String(e));
    }
  }, [inOrder, answered]);

  // After a list arrives, or cannot be read: give the focus back to that run's
  // button, or to the section heading when the run is no longer listed.
  useEffect(() => {
    const runId = returnTo.current;
    if (runId === null || (counts === null && error === null)) return;
    returnTo.current = null;
    writeReturnRun(null);
    const button = Array.from(activityRef.current?.querySelectorAll<HTMLElement>('[data-open-run]') ?? [])
      .find((el) => el.dataset.openRun === runId);
    if (button !== document.activeElement && focusIsFree()) (button ?? activityHeadingRef.current)?.focus();
  }, [recentRuns, counts, error]);

  const openRun = onOpenRun && ((runId: string) => {
    writeReturnRun(runId);
    onOpenRun(runId);
  });

  // Initial load on mount; recurring poll pauses while the tab is hidden.
  useEffect(() => { load(); }, [load]);
  usePolling(load, 30000);

  // A server that does not mount the evidence route is named below the cards,
  // not asked. A stale capability answer is no evidence: ask, the server decides.
  const evidenceCap = useCapabilityState(FEATURE_CAPABILITY.homeEvidence.capability);
  const capabilityStale = useCapabilityStale();
  const evidencePending = !capabilityStale && evidenceCap.state === 'pending';
  const evidenceAbsent = !capabilityStale && isUnavailable(evidenceCap) ? evidenceCap : null;
  const skipEvidence = evidencePending || evidenceAbsent !== null;

  // One-time evidence count fetch (no polling — bundles are immutable)
  useEffect(() => {
    if (skipEvidence) return;
    api.listEvidence()
      .then((data) => {
        setEvidenceError(null);
        const verified = data.bundles.filter((b) => b.verified).length;
        const total = data.total ?? data.count;
        setEvidenceCount({
          // Use the server's true total (accurate even when the bounded page
          // returned fewer bundles than exist on disk — S3 scale slice).
          total,
          verified,
          // Only the listed bundles were opened: an unopened one is not "unverified".
          examined: data.truncated ? data.bundles.length : total,
        });
      })
      .catch((e) => {
        if (isRefusal(e)) setEvidenceCount(null);
        setEvidenceError(e instanceof Error ? e.message : String(e));
      })
      .finally(evidenceRead.settled);
  }, [skipEvidence, evidenceRead.attempt, evidenceRead.settled]);

  // 7-day cost summary from ClickHouse (graceful no-op when not configured)
  useEffect(() => {
    if (!getConnection().token) return;
    authedFetch('/api/cost/report?days=7')
      .then(r => r.ok ? r.json() : Promise.reject(new Error(`HTTP ${r.status}`)))
      .then((data: CaptureGapCounts & { ok?: boolean; totals?: { cost_usd: number | null } | null; by_model?: Array<{ calls: number }>; aggregate?: CostAggregate }) => {
        setCostError(null);
        if (data.ok) {
          // Capsules left unread: no calls were counted, which is not zero calls.
          const calls = data.aggregate?.condition === 'truncated_source'
            ? null
            : (data.by_model ?? []).reduce((s, m) => s + (m.calls ?? 0), 0);
          // ADR-0234 D2: an unpriced or unavailable cost is not $0 — keep it null.
          const refused = data.aggregate ? !data.aggregate.computable : false;
          setCostSummary({
            cost_usd: refused ? null : (data.totals?.cost_usd ?? null),
            calls,
            available: true,
            refusal: refused ? (data.aggregate?.reason ?? 'cost not computable') : null,
            // Runs that could not be read, or unpriced calls: the figures are not the whole.
            // A run that could not record every call leaves both figures low.
            costAtLeast: !!data.aggregate?.notes?.cost_is_lower_bound || !!data.runs_with_capture_gaps,
            callsAtLeast: !!data.aggregate?.notes?.unreadable_runs || !!data.runs_with_capture_gaps,
            gaps: data,
            unchecked: data.aggregate?.notes?.unreadable_runs_checked === false,
          });
        }
      })
      .catch((e) => setCostError(e instanceof Error ? e.message : String(e)))
      .finally(costRead.settled);
  }, [costRead.attempt, costRead.settled]);

  // One-time system health fetch. The detail needs the credential: without it the server
  // answers only `ok` and `version`, and the card stays empty.
  useEffect(() => {
    if (!getConnection().token) return;
    authedFetch('/api/health')
      .then(r => r.ok ? r.json() : Promise.reject(new Error(`HTTP ${r.status}`)))
      .then((data: Partial<SystemHealth>) => {
        if (typeof data.db_path === 'string') {
          setSystemHealth(data as SystemHealth);
          setHealthError(null);
        } else {
          setHealthError('the server answered without the detail');
        }
      })
      .catch((e) => setHealthError(e instanceof Error ? e.message : String(e)))
      .finally(healthRead.settled);
  }, [healthRead.attempt, healthRead.settled]);
  // What the key store, OPA and NovaSeal were before an outage says nothing about them now.
  useEffect(() => { if (!serverReachable) setSystemHealth(null); }, [serverReachable]);

  const evidence = evidenceAbsent ? null : evidenceCount;
  const newestOnly = evidence !== null && evidence.examined < evidence.total ? ` (newest ${evidence.examined})` : '';

  // #273: /api/stats counts by recorded status, so a capture that stopped part way
  // (recorded `success`) is in "recorded success" there. A current server also sends
  // `incomplete_run_count` for the whole store, used when present. An older server does
  // not: then only the recent runs listed below carry the flag, and the header names the
  // incomplete ones it sees. Either way it never says "all passing". The stats may be up
  // to 30 s older than the run list, so the store count never shows fewer than the
  // recent runs flagged.
  const recentIncomplete = recentRuns.filter(r => r.capture_incomplete === true).length;
  const serverIncomplete = counts?.incompleteRuns ?? null;
  const storeIncomplete = serverIncomplete === null ? null : Math.max(serverIncomplete, recentIncomplete);
  const anyIncomplete = (storeIncomplete ?? 0) > 0 || recentIncomplete > 0;
  // The newest request failed, or the server went away, and what is on screen is older than it.
  const stale = (error !== null || outage.outdated) && counts !== null;

  return (
    <div className="space-y-4">
      {/* Status bar */}
      <div className="flex flex-wrap items-center gap-x-5 gap-y-1.5 px-1 py-2 text-xs border-b border-[var(--color-border)]">
        {counts ? (
          <>
            {counts.failedRuns === null ? (
              <span title={counts.runsRefusal ?? undefined} data-testid="home-runs-refusal">
                <StatusPill stale={stale} ok={false} label="Run counts withheld — index incomplete" />
              </span>
            ) : (
              <StatusPill stale={stale} ok={counts.failedRuns === 0} label={counts.failedRuns === 0 ? 'No failed runs' : `${counts.failedRuns} failed run${counts.failedRuns === 1 ? '' : 's'}`} onOpen={counts.failedRuns ? () => onNavigate('runs') : undefined} />
            )}
            {storeIncomplete !== null ? (storeIncomplete > 0 && (
              <span data-testid="home-incomplete" title="Captures that stopped before their final manifest, in the whole store; nova validate fails them. They are also counted by recorded status.">
                <StatusPill stale={stale} ok={false} label={`${storeIncomplete} capture${storeIncomplete === 1 ? '' : 's'} incomplete`} onOpen={() => onNavigate('runs')} />
              </span>
            )) : recentIncomplete > 0 && (
              <span data-testid="home-recent-incomplete" title="A capture that stopped before its final manifest; nova validate fails it.">
                <StatusPill stale={stale} ok={false} label={`${recentIncomplete} recent capture${recentIncomplete === 1 ? '' : 's'} incomplete`} onOpen={() => onNavigate('runs')} />
              </span>
            )}
            <StatusPill stale={stale} ok={counts.pendingEval === 0} label={counts.pendingEval === 0 ? 'No pending evals' : `${counts.pendingEval} pending eval`} onOpen={counts.pendingEval ? () => onNavigate('registry') : undefined} />
            {/* Reachability only: the stats call just answered (or, if the latest poll
                failed, did not). It says nothing about registry integrity. */}
            <StatusPill ok={!error && serverReachable} label={error || !serverReachable ? 'Registry unreachable' : 'Registry reachable'} />
          </>
        ) : (
          <span className="text-[var(--color-text-faint)]">{error ? 'Status unknown: the server state could not be loaded.' : 'Loading status…'}</span>
        )}
        <span className="ml-auto flex items-center gap-4">
          {error && (
            <span className="text-[var(--color-status-failure)]">
              {error}{' '}
              <button type="button" onClick={() => void load()} className="underline" aria-label="Retry loading status">Retry</button>
            </span>
          )}
          <span className="text-[var(--color-text-faint)]">auto-refresh 30s</span>
        </span>
      </div>
      {counts && (
        <details className="px-1 text-[11px] text-[var(--color-text-faint)]">
          <summary className="cursor-pointer min-h-6 w-fit">What these counts mean</summary>
          <ul className="mt-1 space-y-1">
            <li>Failed runs: every run whose recorded status is not success, also aborted and still running ones. Runs filters by one status at a time, so the count opens the whole list.</li>
            <li>Captures: those counted here stopped before their final manifest. Runs has no filter for them; its list marks each one. An older server counts only the recent runs.</li>
            <li>Pending eval: assets in staging, listed in the Registry.</li>
            <li>Registry reachable: the last request for these counts was answered. It says nothing about its integrity.</li>
            <li>Last known: the newest request failed, so the figure is from an earlier answer.</li>
          </ul>
        </details>
      )}

      {/* Journey cards */}
      {/* As many columns as fit: the open sidebar takes part of the window's width. */}
      <div className="grid gap-3 grid-cols-[repeat(auto-fit,minmax(min(100%,13rem),1fr))]">
        <JourneyCard
          icon="🔍"
          title="Debug & Investigate"
          description="Inspect runs, trace waterfalls, diff against a known-good capsule, replay forensically."
          stats={[
            { value: counts?.totalRuns ?? '—', label: lastKnown('total runs', stale) },
            { value: counts?.failedRuns ?? '—', label: lastKnown('failed', stale), tone: (counts?.failedRuns ?? 0) > 0 ? 'failure' : 'normal' },
            // Recorded status `success`, incomplete captures included (see storeIncomplete).
            { value: counts?.passedRuns ?? '—', label: lastKnown('recorded success', stale), tone: anyIncomplete || stale || !counts?.passedRuns ? 'normal' : 'success' },
            // Only with the server's store-wide count: a count of recent runs is not a total.
            ...(storeIncomplete !== null
              ? [{ value: storeIncomplete, label: lastKnown('incomplete', stale), tone: storeIncomplete > 0 ? 'pending' as const : 'normal' as const }]
              : []),
          ]}
          cta="Go to Runs"
          onClick={() => onNavigate('runs')}
          accentClass="bg-gradient-to-r from-[var(--color-accent)] to-blue-500"
        />
        <JourneyCard
          icon="🏛"
          title="Govern & Promote"
          description="Manage the asset registry, run eval suites, gate promotions, track eval trends."
          stats={[
            { value: counts?.totalAssets ?? '—', label: lastKnown('assets', stale) },
            { value: counts?.pendingEval ?? '—', label: lastKnown('pending eval', stale), tone: (counts?.pendingEval ?? 0) > 0 ? 'pending' : 'normal' },
            { value: counts?.productionAssets ?? '—', label: lastKnown('production', stale) },
          ]}
          cta="Go to Registry"
          onClick={() => onNavigate('registry')}
          accentClass="bg-gradient-to-r from-cyan-500 to-teal-500"
        />
        <JourneyCard
          icon="🔐"
          title="Audit & Verify"
          description="Walk the provenance chain, verify evidence bundles, export signed reports for compliance."
          stats={[
            { value: evidence !== null ? evidence.total : '—', label: lastKnown('evidence bundles', stale) },
            { value: evidence !== null ? evidence.verified : '—', label: lastKnown(`verified${newestOnly}`, stale), tone: stale || !evidence?.verified ? 'normal' : 'success' },
            // No policy-violation count is served to this page, so none is shown (it read a
            // constant "0 violations" in green — review frontend-dashboard-14). What the
            // page does know is how many bundles are not verified.
            {
              value: evidence !== null ? Math.max(evidence.examined - evidence.verified, 0) : '—',
              label: lastKnown(`not verified${newestOnly}`, stale),
              tone: evidence !== null && evidence.examined > evidence.verified ? 'pending' : 'normal',
            },
          ]}
          cta="Go to Evidence"
          onClick={() => onNavigate('evidence')}
          accentClass="bg-gradient-to-r from-amber-600 to-orange-700"
        />
        {costSummary?.available && (
          <JourneyCard
            icon="💰"
            title="Cost & Usage"
            description="LLM token spend, model call counts, and per-run cost breakdown — last 7 days."
            stats={[
              { value: costSummary.calls == null ? '—' : costSummary.callsAtLeast ? `≥ ${costSummary.calls}` : costSummary.calls, label: lastKnown('model calls', stale) },
              {
                value: costSummary.cost_usd == null ? '—' : `${costSummary.costAtLeast ? '≥ ' : ''}$${costSummary.cost_usd.toFixed(4)}`,
                label: lastKnown(costSummary.refusal ? `7d spend — ${costSummary.refusal}`
                  : costSummary.costAtLeast ? '7d spend — lower bound'
                  : costSummary.unchecked ? '7d spend — may be partial'
                  : '7d spend', stale),
              },
            ]}
            cta="Go to Cost"
            onClick={() => onNavigate('cost')}
            accentClass="bg-gradient-to-r from-[var(--color-edge-attested-by)] to-[var(--color-edge-evaluated-by)]"
          />
        )}
      </div>

      <CaptureGapNotice source={costSummary?.gaps} />

      {evidenceAbsent && (
        <FeatureUnavailable {...unavailableProps(FEATURE_CAPABILITY.homeEvidence, evidenceAbsent)} />
      )}

      {!evidenceAbsent && (
        <LoadFailedNotice
          what="evidence bundle counts"
          effect="How many bundles exist is unknown."
          error={evidenceError}
          retrying={evidenceRead.retrying}
          onRetry={evidenceRead.retry}
        />
      )}
      <LoadFailedNotice
        what="the 7-day cost summary"
        effect="The cost is unknown, not zero."
        error={costError}
        retrying={costRead.retrying}
        onRetry={costRead.retry}
      />

      {/* Bottom row: activity + resume */}
      <div className="grid gap-3 lg:grid-cols-2">
        {/* Recent activity */}
        <div ref={activityRef} className="rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-raised)] overflow-hidden">
          <div className="flex items-center justify-between px-4 py-2.5 border-b border-[var(--color-border)]">
            <h2
              ref={activityHeadingRef}
              tabIndex={-1}
              className="text-xs font-semibold text-[var(--color-text-muted)] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--color-accent)]"
            >
              {lastKnown('Recent Activity', stale)}
            </h2>
            <button
              onClick={() => onNavigate('runs')}
              className="text-[10px] text-[var(--color-accent)] hover:underline"
            >
              View all →
            </button>
          </div>
          {recentRuns.length > 0
            ? recentRuns.map((r, i) => <ActivityRow key={r.run_id ?? i} run={r} onOpen={openRun} />)
            : (
              counts
                ? <EmptyState variant="inline" message={stale ? 'No runs at the last answer; the list could not be refreshed.' : 'No runs yet.'} />
                : error
                  ? <p className="px-4 py-6 text-xs text-[var(--color-text-faint)]">Recent runs could not be loaded, so whether there are any is unknown.</p>
                  : <Loading />
            )
          }
        </div>

        {/* Resume last session */}
        <div className="rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-raised)] overflow-hidden">
          <div className="px-4 py-2.5 border-b border-[var(--color-border)]">
            <h2 className="text-xs font-semibold text-[var(--color-text-muted)]">Resume Last Session</h2>
          </div>
          <div className="p-3 space-y-2">
            {resumeItems.length > 0
              ? resumeItems.map((item) => (
                  <button
                    key={`${item.tab}:${item.label}`}
                    onClick={() => onNavigate(item.tab)}
                    title={isStale(item.ts) ? `Last updated ${relativeTime(item.ts!)} — may be stale` : ''}
                    className={clsx(
                      'w-full flex items-center gap-3 p-2.5 rounded border bg-[var(--color-bg-sunken)] hover:border-[var(--color-accent)] transition-colors text-left',
                      isStale(item.ts) ? 'border-[var(--color-status-pending)]' : 'border-[var(--color-border)]',
                    )}
                  >
                    <span aria-hidden="true" className="text-base shrink-0">{item.icon}</span>
                    <div className="flex-1 min-w-0">
                      <div className="text-xs font-medium text-[var(--color-text-muted)] truncate">{item.label}</div>
                      <div className="text-[10px] text-[var(--color-text-faint)] truncate">{isStale(item.ts) && 'may be stale · '}{item.meta}</div>
                    </div>
                    <span aria-hidden="true" className="text-[var(--color-text-faint)] shrink-0">→</span>
                  </button>
                ))
              : <p className="px-1 py-4 text-xs text-[var(--color-text-faint)]">Nothing to resume yet — open a run, diff, or asset to start tracking.</p>
            }
          </div>
        </div>
      </div>

      {/* System Health card (DD-5) */}
      <SystemHealthCard
        health={serverReachable ? systemHealth : null}
        error={serverReachable ? healthError : 'the server cannot be reached'}
        retrying={healthRead.retrying}
        onRetry={healthRead.retry}
      />
    </div>
  );
}
