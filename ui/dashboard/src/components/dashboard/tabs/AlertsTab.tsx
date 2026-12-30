import { useCallback, useEffect, useMemo, useState } from 'react';
import { api, type AlertRow, type AlertSeverity } from '../../../lib/api';
import TabShell from './TabShell';
import DataTable, { type Column } from '../../ui/DataTable';
import TruncationNotice from '../../ui/TruncationNotice';
import Badge from '../../ui/primitives/Badge';
import Button from '../../ui/primitives/Button';
import { useLivePoll } from '../../../lib/useLivePoll';
import { FRESHNESS_TICK_MS, refusalText } from '../../../lib/freshness';
import { staleAfterMs } from '../../../lib/pollFreshness';
import PollFreshnessIndicator from '../../ui/PollFreshnessIndicator';
import LoadError from '../../ui/LoadError';
import TriagePanel from '../triage/TriagePanel';
import StateBadge, { DataStateBadge } from '../triage/StateBadge';
import { alertTriage } from '../triage/triageModel';
import { ALERTING_OFF_REASON, alertCounts, alertWindow, skippedLines, type CountValue } from '../triage/alertCounts';
import type { InvestigationLinkContext, InvestigationTarget } from '../../../lib/investigationContext';
import EmptyState from '../../ui/EmptyState';
import PartNotice from '../../ui/PartNotice';
import FeatureUnavailable from '../../ui/FeatureUnavailable';

// Operational alerts feed (ADR-0192). Reads /api/alerts/recent — the
// hash-chained audit log's alert.delivery entries merged with recent ops.*
// events. Read-only surface; alerting is configured server-side via
// NOVA_ALERTS_*. Status colors reuse the theme's reserved status tokens
// (never the categorical chart palette) and always ship with a text label.

const labelClass =
  'text-2xs font-mono uppercase tracking-wider text-[var(--color-text-faint)]';

const ALERTS_LIMIT = 100;

/** Auto-refresh interval while the tab is visible and the last poll succeeded. */
export const ALERTS_POLL_MS = 15_000;

const OUTCOME_LABEL: Record<string, string> = {
  emitted: 'emitted',
  delivered: 'delivered',
  failed: 'delivery failed',
  dropped: 'dropped',
  deduped: 'deduped',
  'no-endpoint': 'no endpoint',
};

function SeverityBadge({ severity }: { severity: AlertSeverity | null }) {
  const sev = severity ?? 'info';
  const tone = sev === 'critical' ? 'danger' : sev === 'warning' ? 'pending' : 'neutral';
  return <Badge tone={tone} dot>{sev}</Badge>;
}

function OutcomeBadge({ outcome }: { outcome: string }) {
  const failed = outcome === 'failed' || outcome === 'dropped';
  const cls = failed
    ? 'text-[var(--color-status-failure)]'
    : outcome === 'delivered'
      ? 'text-[var(--color-status-success)]'
      : 'text-[var(--color-text-faint)]';
  return <span className={`font-mono text-2xs ${cls}`}>{OUTCOME_LABEL[outcome] ?? outcome}</span>;
}

function StatTile({ label, value, tone, caption }: { label: string; value: string; tone?: string; caption?: string }) {
  return (
    <div className="rounded border border-[var(--color-border)] bg-[var(--color-bg-raised)] px-4 py-3">
      <div className={labelClass}>{label}</div>
      <div className={`mt-1 text-xl font-semibold font-mono ${tone ?? 'text-[var(--color-text)]'}`}>
        {value}
      </div>
      {caption && <div className="mt-0.5 text-2xs font-mono text-[var(--color-text-muted)]">{caption}</div>}
    </div>
  );
}

function relativeTime(iso: string): string {
  const then = Date.parse(iso);
  if (Number.isNaN(then)) return iso;
  const secs = Math.max(0, Math.round((Date.now() - then) / 1000));
  if (secs < 60) return `${secs}s ago`;
  if (secs < 3600) return `${Math.floor(secs / 60)}m ago`;
  if (secs < 86400) return `${Math.floor(secs / 3600)}h ago`;
  return `${Math.floor(secs / 86400)}d ago`;
}

/** The condition behind an alert is never reported, so a current row reads `unknown`. */
function columns(stale: boolean): Column<AlertRow>[] {
  return [
  {
    key: 'state',
    header: 'state',
    className: 'w-24',
    render: () => <StateBadge state={stale ? 'stale' : 'unknown'} />,
  },
  {
    key: 'severity',
    header: 'severity',
    className: 'w-24',
    render: (row) => <SeverityBadge severity={row.severity} />,
    sortValue: (row) => row.severity ?? 'info',
  },
  {
    key: 'event_type',
    header: 'event',
    className: 'w-44',
    render: (row) => <span className="font-mono text-[11px]">{row.event_type}</span>,
    sortValue: (row) => row.event_type,
  },
  {
    key: 'subject',
    header: 'subject',
    render: (row) => (
      <span className="font-mono text-[11px] text-[var(--color-text-muted)] truncate">{row.subject}</span>
    ),
  },
  {
    key: 'delivery',
    header: 'delivery',
    className: 'w-48',
    render: (row) => (
      <span className="truncate">
        <OutcomeBadge outcome={row.outcome} />
        {row.endpoint_id && (
          <span className="ml-1 text-2xs font-mono text-[var(--color-text-faint)]">
            → {row.endpoint_id}
            {row.attempts > 1 ? ` (${row.attempts}×)` : ''}
          </span>
        )}
      </span>
    ),
  },
  {
    key: 'when',
    header: 'when',
    className: 'w-20',
    render: (row) => (
      <span className="text-2xs font-mono text-[var(--color-text-faint)]" title={row.timestamp}>
        {relativeTime(row.timestamp)}
      </span>
    ),
    sortValue: (row) => row.timestamp,
  },
  ];
}

export interface AlertsTabProps {
  /** Opens a run view in the app from the triage panel's evidence links (#276). */
  onInvestigate?: (target: InvestigationTarget, ctx: InvestigationLinkContext) => void;
}

export default function AlertsTab({ onInvestigate }: AlertsTabProps = {}) {
  const [auto, setAuto] = useState(true);
  // Issue #276: the alert whose triage panel is open (read-only drill-down).
  const [triage, setTriage] = useState<AlertRow | null>(null);
  // Stable, so the 15 s poll's re-render does not re-run the drawer's focus trap.
  const closeTriage = useCallback(() => setTriage(null), []);

  // Issue #282: polled with backoff after failures, paused while the tab is
  // hidden or offline; the last good data stays visible and is labelled stale.
  const query = useLivePoll(() => api.alertsRecent(ALERTS_LIMIT), ALERTS_POLL_MS, auto);
  const data = query.data;

  // A refused feed may no longer be read, so a panel opened from one of its rows goes with it.
  useEffect(() => {
    if (query.refusal !== null) setTriage(null);
  }, [query.refusal]);

  // Issue #276: the feed is a bounded read — a count is exact only when the
  // server's answer proves nothing was left unread, otherwise "at least N".
  const counts = useMemo(() => (data ? alertCounts(data, ALERTS_LIMIT) : null), [data]);
  const windowInfo = useMemo(() => (data ? alertWindow(data, ALERTS_LIMIT) : null), [data]);
  const skipped = data ? skippedLines(data) : 0;
  // Rows kept from an earlier read are stale: a refresh failed, or none has succeeded for longer
  // than the interval allows (paused, background tab). The tick ages them while nothing is polled.
  const [, setTick] = useState(0);
  useEffect(() => {
    const t = setInterval(() => setTick((n) => n + 1), FRESHNESS_TICK_MS);
    return () => clearInterval(t);
  }, []);
  const lastSuccessAt = query.tracker.lastSuccessAt;
  const stale =
    data !== null &&
    (query.error !== null ||
      (lastSuccessAt !== null && Date.now() - lastSuccessAt > staleAfterMs(ALERTS_POLL_MS)));
  const tableColumns = useMemo(() => columns(stale), [stale]);
  const shownCaption = (value: CountValue) => {
    if (value.text === 'unknown') return 'alerting is off';
    return value.exact ? undefined : `of the ${counts?.shown ?? 0} shown`;
  };

  return (
    <TabShell
      title="Alerts"
      icon="alerts"
      subtitle="Operational alerts (quota, rate-limit, policy, drift, seal, backup) and their delivery outcomes"
      cli={['nova audit-log export', 'nova events emit']}
      help="Read-only feed from the hash-chained audit log + ops.* events. The feed reports no active or resolved state, so a row reads “unknown”; it reads “stale” when it is kept from an earlier refresh, and “partial” marks a feed the server did not prove it read in full. Configure outbound delivery server-side with NOVA_ALERTS_* (Slack/PagerDuty/email/webhook). Alerting is OFF by default (ADR-0192), and while it is off the built-in sources record no alert, so an empty feed is not an all-clear. The feed is a bounded read of the newest log entries: a count is exact only when the server reports it read everything, otherwise it reads “at least N” and says why. Triage (per row, experimental) opens a read-only panel: the run the alert source recorded — or “no run linked” — links to the run, its Events and Integrity views when the alert carries a run id (each missing id is named), a timeline, and copyable next commands; it runs nothing. Its one action, Open incident from this alert, opens the incident form with the claimed run prefilled and marked not verified (needs the operate scope; audited). Acknowledge, silence and assign are not offered here — they belong to your alert receiver. The words next to the pause button say how current the table is (live, paused, update failed, offline); a failed refresh keeps the last good rows and retries with growing delays, but a refusal (HTTP 403) clears them, closes an open triage panel and says access was refused."
      actions={
        <>
          <PollFreshnessIndicator tracker={query.tracker} intervalMs={ALERTS_POLL_MS} subject="Alerts" />
          <Button
            size="sm"
            variant={auto ? 'secondary' : 'ghost'}
            onClick={() => setAuto((a) => !a)}
          >
            {auto ? 'Pause auto-refresh' : 'Resume auto-refresh'}
          </Button>
        </>
      }
    >
      <div className="space-y-4">
        {data && !data.alerting_configured && (
          <div data-testid="alerting-off">
            <FeatureUnavailable
              feature="Alert recording"
              reason="No alert endpoint is configured on this server. NovaFabric’s built-in sources record no alert without one, not even locally, so an empty feed does not mean nothing failed."
              enable="export NOVA_ALERTS_WEBHOOK=<webhook URL>"
              enableNote="set it for nova serve and for the commands that should raise alerts, then restart them"
            />
          </div>
        )}
        {data && query.error && (
          <LoadError
            stale
            what="alerts"
            error={query.error}
            note="The rows below are from the last successful refresh and are not current."
            onRetry={() => void query.refresh()}
          />
        )}
        {counts && (
          <div
            data-testid="alert-data-state"
            className="flex flex-wrap items-center gap-2 text-[11px] font-mono text-[var(--color-text-muted)]"
          >
            {stale && <DataStateBadge state="stale" />}
            {counts.reasons.length > 0 && <DataStateBadge state="partial" />}
            <span>
              Active or resolved: unknown. The feed records that an alert was raised and how its delivery
              went, not whether the condition still holds.
            </span>
          </div>
        )}
        {counts && (
          <div className="grid grid-cols-3 gap-3" data-testid="alert-counts">
            <StatTile
              label="recent alerts"
              value={counts.recent.text}
              caption={counts.recent.text === 'unknown' ? 'alerting is off' : counts.recent.exact ? undefined : 'lower bound'}
            />
            <StatTile
              label="critical"
              value={counts.critical.text}
              caption={shownCaption(counts.critical)}
              tone={counts.critical.n ? 'text-[var(--color-status-failure)]' : undefined}
            />
            <StatTile
              label="delivery failures"
              value={counts.failed.text}
              caption={shownCaption(counts.failed)}
              tone={counts.failed.n ? 'text-[var(--color-status-failure)]' : undefined}
            />
          </div>
        )}
        {windowInfo && (
          <p
            data-testid="alert-source"
            className="text-[11px] font-mono text-[var(--color-text-muted)]"
          >
            Source: <code>GET /api/alerts/recent?limit={ALERTS_LIMIT}</code>. {windowInfo.text}
          </p>
        )}
        {counts && counts.reasons.length > 0 && (
          <p
            role="note"
            aria-label="Why the counts are lower bounds"
            className="rounded border border-[var(--color-border)] bg-[var(--color-bg-raised)] px-3 py-2 text-[11px] font-mono text-[var(--color-text-muted)]"
          >
            Counts are lower bounds: {counts.reasons.join('; ')}.
            {counts.reasons.some((r) => r !== ALERTING_OFF_REASON) && (
              <>
                {' '}Export the audit log (<code>nova audit-log export</code>) for the full history.
              </>
            )}
          </p>
        )}
        <DataTable
          columns={tableColumns}
          rows={data?.alerts ?? []}
          rowKey={(row) => row.id}
          loading={query.loading && !data}
          // A failed refresh keeps the last good rows; the indicator says they are stale.
          // A refusal (403) clears them and says so here.
          error={
            data
              ? null
              : query.refusal !== null
                ? refusalText(query.refusal, 'alerts')
                : query.error
          }
          onRetry={() => void query.refresh()}
          rowHeight={36}
          minWidth={960}
          rowActions={(row) => (
            <Button
              size="sm"
              variant="ghost"
              onClick={() => setTriage(row)}
              aria-label={`Triage alert ${row.event_type} about ${row.subject}`}
            >
              Triage
            </Button>
          )}
          empty={
            // A cut read proves nothing about older alerts: no "none recorded" then.
            data?.truncated === true ? (
              <PartNotice role="note" testId="alerts-part" shown="Partial:">
                the server read only the newest part of its alert logs and found no alert there.
              </PartNotice>
            ) : skipped > 0 ? (
              <PartNotice role="note" testId="alerts-part" shown="Partial:">
                {skipped === 1 ? '1 line' : `${skipped} lines`} of the alert logs could not be read, and no alert was
                found in the rest.
              </PartNotice>
            ) : (
              <EmptyState
                variant="inline"
                message={counts?.alertingOff ? 'No alerts in the logs this server reads.' : 'No operational alerts recorded.'}
                hint={counts?.alertingOff
                  ? 'With no alert endpoint configured, sources record none.'
                  : 'Alerts appear here when a quota breach, sustained rate-limiting, policy violation, drift detection, seal-verify failure, or backup failure fires (ADR-0192).'}
              />
            )
          }
          footer={
            <TruncationNotice
              shown={data?.alerts.length ?? 0}
              hasMore={(data?.alerts.length ?? 0) >= ALERTS_LIMIT}
              hint="showing the most recent — export the audit log for full history"
            />
          }
        />
      </div>
      {triage && <TriagePanel model={alertTriage(triage)} onClose={closeTriage} onInvestigate={onInvestigate} />}
    </TabShell>
  );
}
