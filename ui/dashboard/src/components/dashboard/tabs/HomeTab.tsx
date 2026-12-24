import { useState, useEffect, useCallback } from 'react';
import { clsx } from 'clsx';
import { api, getConnection, type CostAggregate, type RunSummary } from '../../../lib/api';
import { authedFetch } from '../../../lib/authedFetch';
import { RESUME_KEY } from '../../../lib/signOutMemory';
import { relativeTime } from '../../../lib/time';
import { usePolling } from '../../../lib/usePolling';
import type { Tab } from '../Sidebar';
import { FEATURE_CAPABILITY, isUnavailable, unavailableProps, useCapabilityStale, useCapabilityState } from '../../../lib/featureGate';
import FeatureUnavailable from '../../ui/FeatureUnavailable';
import { LoadFailedNotice } from '../../ui/SuggestionsNotice';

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

function readResume(): ResumeItem[] {
  try {
    const raw = localStorage.getItem(RESUME_KEY);
    return raw ? (JSON.parse(raw) as ResumeItem[]) : [];
  } catch { return []; }
}

export function writeResumeItem(item: ResumeItem): void {
  try {
    const existing = readResume().filter((r) => r.tab !== item.tab || r.label !== item.label);
    const updated = [{ ...item, ts: new Date().toISOString() }, ...existing].slice(0, 3);
    localStorage.setItem(RESUME_KEY, JSON.stringify(updated));
  } catch { /* ignore */ }
}

// ── Sub-components ────────────────────────────────────────────────────

function StatusPill({ ok, label }: { ok: boolean; label: string }) {
  return (
    <span className="flex items-center gap-1.5 text-[11px] text-[var(--color-text-faint)]">
      <span className={clsx(
        'w-1.5 h-1.5 rounded-full shrink-0',
        ok ? 'bg-[var(--color-status-success)]' : 'bg-[var(--color-status-failure)]',
      )} aria-hidden="true" />
      {label}
    </span>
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

function ActivityRow({ run }: { run: RunSummary }) {
  // #273: a capture that stopped part way is not a success, whatever status it recorded.
  const incomplete = run.capture_incomplete === true;
  const ok = run.status === 'success' && !incomplete;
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
      <span
        aria-hidden="true"
        className={clsx(
          'w-1.5 h-1.5 rounded-full shrink-0',
          ok ? 'bg-[var(--color-status-success)]' : incomplete ? 'bg-[var(--color-status-pending)]' : 'bg-[var(--color-status-failure)]',
        )}
      />
      <span className="flex-1 min-w-0 font-mono text-[var(--color-text-muted)] truncate" title={run.command.join(' ')}>
        {run.command.join(' ')}
      </span>
      <span className="shrink-0 text-[var(--color-text-faint)]">{relTime}</span>
      <span className={clsx(
        'shrink-0 text-[9px] uppercase tracking-wider px-1.5 py-px rounded',
        ok
          ? 'bg-[color-mix(in_oklab,var(--color-status-success)_12%,transparent)] text-[var(--color-status-success)]'
          : incomplete
            ? 'bg-[color-mix(in_oklab,var(--color-status-pending)_12%,transparent)] text-[var(--color-status-pending)]'
            : 'bg-[color-mix(in_oklab,var(--color-status-failure)_12%,transparent)] text-[var(--color-status-failure)]',
      )} title={incomplete ? `Capture incomplete; recorded status: ${run.status ?? 'none'}` : undefined}>
        {incomplete ? 'capture incomplete' : (run.status ?? '—')}
      </span>
    </div>
  );
}

// ── System Health Card ────────────────────────────────────────────────

function SystemHealthCard({ health, error, onRetry }: { health: SystemHealth | null; error: string | null; onRetry: () => void }) {
  if (!health) {
    return (
      <div className="rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-raised)] overflow-hidden">
        <div className="px-4 py-2.5 border-b border-[var(--color-border)]">
          <h2 className="text-xs font-semibold text-[var(--color-text-muted)]">System Health</h2>
        </div>
        <div className="px-4 py-4 text-xs text-[var(--color-text-faint)]">
          {error === null ? 'Loading…' : (
            <LoadFailedNotice
              what="system health"
              effect="The state of the key store, OPA and NovaSeal is unknown."
              error={error}
              onRetry={onRetry}
            />
          )}
        </div>
      </div>
    );
  }

  const hasAmber = !health.opa_available || !health.novaseal_configured;
  const truncatedPath = health.db_path.length > 40
    ? `…${health.db_path.slice(-40)}`
    : health.db_path;

  const borderClass = hasAmber
    ? 'border-[color-mix(in_oklab,var(--color-status-pending)_35%,var(--color-border))]'
    : 'border-[var(--color-border)]';

  return (
    <div className={clsx('rounded-lg border bg-[var(--color-bg-raised)] overflow-hidden', borderClass)}>
      <div className="px-4 py-2.5 border-b border-[var(--color-border)] flex items-center justify-between">
        <h2 className="text-xs font-semibold text-[var(--color-text-muted)]">System Health</h2>
        <span className="text-[10px] font-mono text-[var(--color-text-faint)]">schema {health.schema_version}</span>
      </div>
      <div className="px-4 py-3 space-y-2">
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

        {/* Hint */}
        <p className="text-[9px] text-[var(--color-text-faint)] font-mono pt-1">
          Run <code className="px-1 py-px rounded bg-[var(--color-bg-sunken)] border border-[var(--color-border)]">nova doctor</code> for full diagnostics
        </p>
      </div>
    </div>
  );
}

// ── Staleness helpers ─────────────────────────────────────────────────

const STALE_MS = 24 * 60 * 60 * 1000;
const isStale = (ts: string | undefined) => ts ? Date.now() - new Date(ts).getTime() > STALE_MS : false;

// ── Main component ────────────────────────────────────────────────────

export default function HomeTab({ onNavigate }: { onNavigate: (tab: Tab) => void }) {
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
  const [evidenceTry, setEvidenceTry] = useState(0);
  const [costTry, setCostTry] = useState(0);
  const [healthTry, setHealthTry] = useState(0);
  const [costSummary, setCostSummary] = useState<{ cost_usd: number | null; calls: number | null; available: boolean; refusal: string | null; costAtLeast: boolean; callsAtLeast: boolean; unchecked: boolean } | null>(null);

  const load = useCallback(async () => {
    setError(null);
    try {
      const [statsRes, runsRes] = await Promise.all([
        api.getStats(),
        api.listRuns({ limit: 10 }),
      ]);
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
      setError(e instanceof Error ? e.message : String(e));
    }
  }, []);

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
      .catch((e) => setEvidenceError(e instanceof Error ? e.message : String(e)));
  }, [skipEvidence, evidenceTry]);

  // 7-day cost summary from ClickHouse (graceful no-op when not configured)
  useEffect(() => {
    if (!getConnection().token) return;
    authedFetch('/api/cost/report?days=7')
      .then(r => r.ok ? r.json() : Promise.reject(new Error(`HTTP ${r.status}`)))
      .then((data: { ok?: boolean; totals?: { cost_usd: number | null } | null; by_model?: Array<{ calls: number }>; aggregate?: CostAggregate }) => {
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
            costAtLeast: !!data.aggregate?.notes?.cost_is_lower_bound,
            callsAtLeast: !!data.aggregate?.notes?.unreadable_runs,
            unchecked: data.aggregate?.notes?.unreadable_runs_checked === false,
          });
        }
      })
      .catch((e) => setCostError(e instanceof Error ? e.message : String(e)));
  }, [costTry]);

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
      .catch((e) => setHealthError(e instanceof Error ? e.message : String(e)));
  }, [healthTry]);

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

  return (
    <div className="space-y-4">
      {/* Status bar */}
      <div className="flex flex-wrap items-center gap-x-5 gap-y-1.5 px-1 py-2 text-xs border-b border-[var(--color-border)]">
        {counts ? (
          <>
            {counts.failedRuns === null ? (
              <span title={counts.runsRefusal ?? undefined} data-testid="home-runs-refusal">
                <StatusPill ok={false} label="Run counts withheld — index incomplete" />
              </span>
            ) : (
              <StatusPill ok={counts.failedRuns === 0} label={counts.failedRuns === 0 ? 'No failed runs' : `${counts.failedRuns} failed run${counts.failedRuns === 1 ? '' : 's'}`} />
            )}
            {storeIncomplete !== null ? (storeIncomplete > 0 && (
              <span data-testid="home-incomplete" title="Captures that stopped before their final manifest, in the whole store; nova validate fails them. They are also counted by recorded status.">
                <StatusPill ok={false} label={`${storeIncomplete} capture${storeIncomplete === 1 ? '' : 's'} incomplete`} />
              </span>
            )) : recentIncomplete > 0 && (
              <span data-testid="home-recent-incomplete" title="A capture that stopped before its final manifest; nova validate fails it.">
                <StatusPill ok={false} label={`${recentIncomplete} recent capture${recentIncomplete === 1 ? '' : 's'} incomplete`} />
              </span>
            )}
            <StatusPill ok={counts.pendingEval === 0} label={counts.pendingEval === 0 ? 'No pending evals' : `${counts.pendingEval} pending eval`} />
            {/* Reachability only: the stats call just answered (or, if the latest poll
                failed, did not). It says nothing about registry integrity. */}
            <StatusPill ok={!error} label={error ? 'Registry unreachable' : 'Registry reachable'} />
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

      {/* Journey cards */}
      {/* As many columns as fit: the open sidebar takes part of the window's width. */}
      <div className="grid gap-3 grid-cols-[repeat(auto-fit,minmax(min(100%,13rem),1fr))]">
        <JourneyCard
          icon="🔍"
          title="Debug & Investigate"
          description="Inspect runs, trace waterfalls, diff against a known-good capsule, replay forensically."
          stats={[
            { value: counts?.totalRuns ?? '—', label: 'total runs' },
            { value: counts?.failedRuns ?? '—', label: 'failed', tone: (counts?.failedRuns ?? 0) > 0 ? 'failure' : 'normal' },
            // Recorded status `success`, incomplete captures included (see storeIncomplete).
            { value: counts?.passedRuns ?? '—', label: 'recorded success', tone: anyIncomplete ? 'normal' : 'success' },
            // Only with the server's store-wide count: a count of recent runs is not a total.
            ...(storeIncomplete !== null
              ? [{ value: storeIncomplete, label: 'incomplete', tone: storeIncomplete > 0 ? 'pending' as const : 'normal' as const }]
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
            { value: counts?.totalAssets ?? '—', label: 'assets' },
            { value: counts?.pendingEval ?? '—', label: 'pending eval', tone: (counts?.pendingEval ?? 0) > 0 ? 'pending' : 'normal' },
            { value: counts?.productionAssets ?? '—', label: 'production', tone: 'success' },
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
            { value: evidence !== null ? evidence.total : '—', label: 'evidence bundles' },
            { value: evidence !== null ? evidence.verified : '—', label: `verified${newestOnly}`, tone: 'success' },
            // No policy-violation count is served to this page, so none is shown (it read a
            // constant "0 violations" in green — review frontend-dashboard-14). What the
            // page does know is how many bundles are not verified.
            {
              value: evidence !== null ? Math.max(evidence.examined - evidence.verified, 0) : '—',
              label: `unverified${newestOnly}`,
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
              { value: costSummary.calls == null ? '—' : costSummary.callsAtLeast ? `≥ ${costSummary.calls}` : costSummary.calls, label: 'model calls' },
              {
                value: costSummary.cost_usd == null ? '—' : `${costSummary.costAtLeast ? '≥ ' : ''}$${costSummary.cost_usd.toFixed(4)}`,
                label: costSummary.refusal ? `7d spend — ${costSummary.refusal}`
                  : costSummary.costAtLeast ? '7d spend — lower bound'
                  : costSummary.unchecked ? '7d spend — may be incomplete'
                  : '7d spend',
              },
            ]}
            cta="Go to Cost"
            onClick={() => onNavigate('cost')}
            accentClass="bg-gradient-to-r from-green-600 to-emerald-500"
          />
        )}
      </div>

      {evidenceAbsent && (
        <FeatureUnavailable {...unavailableProps(FEATURE_CAPABILITY.homeEvidence, evidenceAbsent)} />
      )}

      {!evidenceAbsent && (
        <LoadFailedNotice
          what="evidence bundle counts"
          effect="How many bundles exist is unknown."
          error={evidenceError}
          onRetry={() => setEvidenceTry((n) => n + 1)}
        />
      )}
      <LoadFailedNotice
        what="the 7-day cost summary"
        effect="The cost is unknown, not zero."
        error={costError}
        onRetry={() => setCostTry((n) => n + 1)}
      />

      {/* Bottom row: activity + resume */}
      <div className="grid gap-3 lg:grid-cols-2">
        {/* Recent activity */}
        <div className="rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-raised)] overflow-hidden">
          <div className="flex items-center justify-between px-4 py-2.5 border-b border-[var(--color-border)]">
            <h2 className="text-xs font-semibold text-[var(--color-text-muted)]">Recent Activity</h2>
            <button
              onClick={() => onNavigate('runs')}
              className="text-[10px] text-[var(--color-accent)] hover:underline"
            >
              View all →
            </button>
          </div>
          {recentRuns.length > 0
            ? recentRuns.map((r) => <ActivityRow key={r.run_id} run={r} />)
            : (
              <p className="px-4 py-6 text-xs text-[var(--color-text-faint)]">
                {counts ? 'No runs yet.' : error ? 'Recent runs could not be loaded, so whether there are any is unknown.' : 'Loading…'}
              </p>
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
                      <div className="text-[10px] text-[var(--color-text-faint)] truncate">{item.meta}</div>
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
      <SystemHealthCard health={systemHealth} error={healthError} onRetry={() => setHealthTry((n) => n + 1)} />
    </div>
  );
}
