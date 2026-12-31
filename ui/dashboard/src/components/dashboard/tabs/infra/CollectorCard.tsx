// DD-2: Collector Status Card. Extracted verbatim from InfraTab.tsx
// (dashboard-modernization split).
import { useEffect, useState } from 'react';
import { api, ServeApiError } from '../../../../lib/api';
import { usePolling } from '../../../../lib/usePolling';
import { collectorFreshnessText } from '../../../../lib/collectorFreshness';
import { COLLECTOR_LIMIT } from '../../../../lib/metricLimits';
import { BADGE_COLOR, StatRow } from './badges';
import { DataStateBadge } from '../../triage/StateBadge';
import { useAnswerOrder, useOutage } from '../../../../lib/useOutage';
import { isRefusal } from '../../../../lib/freshness';
import EmptyState from '../../../ui/EmptyState';

type CollectorData = Awaited<ReturnType<typeof api.collectorStatus>>;

export default function CollectorCard({ serverReachable = true }: { serverReachable?: boolean } = {}) {
  const [data, setData] = useState<CollectorData | null>(null);
  const [lastChecked, setLastChecked] = useState<Date | null>(null);
  const [loading, setLoading] = useState(false);
  // #283: a server without the collector-status route is "not reported", not
  // an endless "Checking collector…".
  const [unreachable, setUnreachable] = useState(false);
  // Any other failed read (5xx, network, timeout) is a failed check, not "not reported";
  // and when it follows a good read, the stats on screen are no longer current.
  const [pollError, setPollError] = useState<string | null>(null);

  const inOrder = useAnswerOrder();
  const doFetch = () => {
    const take = inOrder();
    setLoading(true);
    api.collectorStatus()
      .then((d) => {
        if (!take()) return;
        outage.answered();
        setData(d);
        setUnreachable(false);
        setPollError(null);
        setLastChecked(new Date());
      })
      .catch((e: unknown) => {
        if (!take()) return;
        // A refusal (403): what was shown before may no longer be read, so it goes.
        if (isRefusal(e)) setData(null);
        if (e instanceof ServeApiError && e.status === 404) {
          setUnreachable(true);
          setPollError(null);
        } else {
          setPollError(e instanceof Error ? e.message : String(e));
        }
      })
      .finally(() => setLoading(false));
  };

  // Initial load on mount; recurring poll pauses while the tab is hidden.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  useEffect(() => { doFetch(); }, []);
  usePolling(doFetch, 5000);
  const outage = useOutage(serverReachable, doFetch);
  // Kept figures are stale after a failed check, or from before an outage: never "Detected".
  const stale = data !== null && (pollError !== null || unreachable || outage.outdated);
  const failedBecause = pollError
    ?? (unreachable ? 'collector status is no longer reported by this server' : null)
    ?? (serverReachable ? null : 'the server is unreachable');

  const freshness = data?.detected ? collectorFreshnessText(data.stale, data.age_seconds) : null;

  const relativeTime = lastChecked
    ? (() => {
        const sec = Math.floor((Date.now() - lastChecked.getTime()) / 1000);
        if (sec < 5) return 'just now';
        if (sec < 60) return `${sec}s ago`;
        return `${Math.floor(sec / 60)}m ago`;
      })()
    : null;

  return (
    <div className="rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-raised)] p-4 space-y-3">
      <div className="flex items-start justify-between gap-3">
        <div>
          <div className="flex items-center gap-2 flex-wrap">
            <h3 className="text-sm font-semibold text-[var(--color-text)]">Collector — Cluster-Scale Event Ingestion</h3>
            <span className={`text-2xs uppercase tracking-wider px-1.5 py-0.5 rounded border font-medium ${BADGE_COLOR['partial']}`}>
              needs an external writer
            </span>
          </div>
          <div className="text-[10px] text-[var(--color-text-faint)] mt-0.5 font-mono">Phase 2 — v0.12</div>
        </div>
        <button
          onClick={doFetch}
          disabled={loading}
          className="shrink-0 text-[10px] px-2 py-1 rounded border border-[var(--color-border)] text-[var(--color-text-muted)] hover:bg-[var(--color-bg-sunken)] disabled:opacity-50"
        >
          {loading ? 'Checking…' : 'Refresh'}
        </button>
      </div>

      <p className="text-xs text-[var(--color-text-muted)] leading-relaxed">
        Go event collector for HPC/Kubernetes environments — cap-001 rename-commit JSONL spool, NovaSeal batch signing (ADR-0043). Its Prometheus metrics are defined in code, but no binary serves them yet.
      </p>

      <div>
        <div className="text-[10px] font-medium uppercase tracking-wider text-[var(--color-text-faint)] mb-1.5">Experimental</div>
        <ul className="space-y-0.5">
          {[
            'novafabric-collector binary (Go, collector/ in the NovaFabric repository)',
            'novafabric-verifier — offline signature verifier',
            'deploy/hpc/ — prolog.sh, epilog.sh, NATS templates, Ansible playbook',
            'deploy/k8s/ — DaemonSet (Fluent Bit), ConfigMap, Secret',
            '1000-event reference corpus for the event envelope',
          ].map((s, i) => (
            <li key={i} className="flex items-start gap-1.5 text-[11px] text-[var(--color-text-muted)]">
              <span aria-hidden="true" className="shrink-0 mt-px text-[var(--color-text-faint)]">•</span>
              {s}
            </li>
          ))}
        </ul>
      </div>

      <div>
        <div className="text-[10px] font-medium uppercase tracking-wider text-[var(--color-text-faint)] mb-1.5">Future design — not implemented</div>
        <ul className="space-y-0.5">
          <li className="flex items-start gap-1.5 text-[11px] text-[var(--color-text-muted)]">
            <span className="shrink-0 mt-px text-[var(--color-text-faint)]" aria-hidden="true">○</span>
            <span>
              novafabric-hpc-hub — NATS leaf lifecycle wrapper. The binary is a stub that exits 1
              (it does not subscribe, sign or publish yet); see ROADMAP.md.
            </span>
          </li>
        </ul>
        <p className="mt-1.5 text-[10px] text-[var(--color-text-faint)]">
          Design target, not a measured result here: 100K events/sec at spool; NovaSeal p99 &lt; 200ms.
        </p>
      </div>

      <div className="rounded border border-[var(--color-border)] bg-[var(--color-bg-sunken)] px-3 py-2.5 space-y-2">
        <div className="flex items-center justify-between">
          <span className="flex items-center gap-2 text-[10px] font-medium uppercase tracking-wider text-[var(--color-text-faint)]">
            Status
            {stale && <DataStateBadge state="stale" />}
          </span>
          {relativeTime && (
            <span className="text-[10px] text-[var(--color-text-faint)]">Last checked: {relativeTime}</span>
          )}
        </div>

        <p className="text-[11px] text-[var(--color-text-faint)] leading-relaxed">
          Nothing in NovaFabric writes this health file, and the collector binary does not write it or
          expose a metrics endpoint. This card shows a status only when an external writer (your own
          tooling) keeps a JSON file up to date; a collector with no such writer reads as not detected.
        </p>
        {data !== null && failedBecause !== null && (
          <p role="alert" className="text-[11px] text-[var(--color-status-failure)]">
            The last check failed ({failedBecause}); the
            status below is from the last successful check{relativeTime ? ` (${relativeTime})` : ''}.
          </p>
        )}
        {data === null && pollError !== null ? (
          <p role="alert" className="text-[11px] text-[var(--color-status-failure)]">
            Could not read the collector status ({pollError}). This is a failed check, not a
            collector that is absent.
          </p>
        ) : data === null && unreachable ? (
          <p className="text-[11px] text-[var(--color-text-faint)]">
            Collector status is not reported by this server. Check the health file instead:{' '}
            <code className="font-mono text-[10px]">~/.novafabric/collector-health.json</code>
          </p>
        ) : data === null ? (
          <p className="text-[11px] text-[var(--color-text-faint)]">Checking collector…</p>
        ) : data.detected ? (
          <div className="grid grid-cols-2 gap-x-4 gap-y-1.5">
            {stale ? (
              <p className="col-span-2 text-[11px] font-medium text-[var(--color-status-pending)]">
                Unknown — detected at the last successful check; the values are from then.
              </p>
            ) : freshness ? (
              <p className="col-span-2 text-[11px] font-medium text-[var(--color-status-pending)]">
                {freshness}
              </p>
            ) : (
              <StatRow label="Status" value={<span className="text-[var(--color-status-success)] font-medium">Detected</span>} />
            )}
            <StatRow label="Version" value={data.collector_version ?? 'unknown'} />
            <StatRow label="Spool lag" value={data.spool_lag != null ? String(data.spool_lag) : 'unknown'} />
            <StatRow label="Signing p99" value={data.signing_p99_ms != null ? `${data.signing_p99_ms.toFixed(1)} ms` : 'unknown'} />
            <StatRow label="Events/sec" value={data.events_per_sec != null ? data.events_per_sec.toLocaleString() : 'unknown'} />
            <StatRow label="Heartbeat" value={data.last_heartbeat ?? 'unknown'} />
            <p className="col-span-2 text-[11px] text-[var(--color-text-faint)]">{COLLECTOR_LIMIT}</p>
            {data.source && (
              <div className="col-span-2">
                <StatRow label="Source" value={<code className="font-mono text-[10px]">{data.source}</code>} />
              </div>
            )}
          </div>
        ) : (
          <div className="space-y-2">
            <div className="flex items-center gap-1.5">
              <span className="w-2 h-2 rounded-full bg-[var(--color-status-pending)]" />
              <span className="text-[11px] text-[var(--color-status-pending)] font-medium">
                {stale ? 'Unknown — not detected at the last successful check' : 'Collector not detected'}
              </span>
            </div>
            <EmptyState variant="line" message={<>
              No health file was found. To show a status, have your own tooling write a JSON object
              with <code className="font-mono text-[10px]">spool_lag</code>,{' '}
              <code className="font-mono text-[10px]">signing_p99_ms</code>,{' '}
              <code className="font-mono text-[10px]">events_per_sec</code>,{' '}
              <code className="font-mono text-[10px]">last_heartbeat</code> and{' '}
              <code className="font-mono text-[10px]">version</code> to one of:
            </>} className="leading-relaxed" />
            <ul className="space-y-1 text-[11px] text-[var(--color-text-muted)]">
              <li><code className="font-mono text-[10px]">$NOVA_COLLECTOR_HEALTH_FILE</code> (when set)</li>
              <li><code className="font-mono text-[10px]">~/.novafabric/collector-health.json</code></li>
              <li><code className="font-mono text-[10px]">/tmp/novafabric-collector-health.json</code> (only if owned by the server's user)</li>
            </ul>
          </div>
        )}
      </div>
    </div>
  );
}
