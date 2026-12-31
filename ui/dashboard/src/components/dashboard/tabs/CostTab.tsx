import { useAskedFor } from '../../../lib/useAskedFor';
import { useCallback, useEffect, useState } from 'react';
import { clsx } from 'clsx';
import { api, type CostAggregate } from '../../../lib/api';
import { SuggestInput } from '../../ui/SuggestInput';
import CaptureGapNotice from '../../ui/CaptureGapNotice';
import SuggestionsNotice from '../../ui/SuggestionsNotice';
import { useRunIdSuggestions } from '../../../lib/useSuggestions';
import ReportChart from '../ReportChart';
import CostToolsPanel from '../CostToolsPanel';
import { FIELD_EDGE } from '../../../lib/fieldClass';
import LoadError from '../../ui/LoadError';
import { readFailureText } from '../../../lib/capabilityState';
import PartNotice from '../../ui/PartNotice';
import OperationStatus from '@/components/ui/OperationStatus';
import CliEquivalent, { NoCliCommand } from '@/components/ui/CliEquivalent';
import { novaCommand } from '../../../lib/shell';

// DB-COST-1 — Cost report tab (v0.19.0, cap-002 / ADR-0066)
// Stub-aware: degrades gracefully when NOVA_CLICKHOUSE_URL is unset.

interface PricingRow {
  model: string;
  input_price_per_1k_usd: number;
  output_price_per_1k_usd: number;
  /** Cache-read price; null when the catalog entry sets none. */
  cached_price_per_1k_usd: number | null;
}

interface CostReport {
  ok: boolean;
  backend: string;
  reason?: string;
  clickhouse_url?: string;
  run_id: string | null;
  days: number;
  /** A refused report withholds figures (`null`, "absent is not zero", ADR-0234), or the block. */
  totals: {
    input_tokens: number | null;
    completion_tokens: number | null;
    calls_without_tokens?: number;
    cost_usd: number | null;
    /** Runs left out because their model calls could not be read; absent when none. */
    unreadable_runs?: number;
  } | null;
  by_model: Array<Record<string, unknown>>;
  unpriced_models?: string[];
  aggregate?: CostAggregate;
  note: string;
  runs_with_capture_gaps?: number;
  capture_gaps_unchecked_runs?: number;
}

const inputClass =
  `${FIELD_EDGE} text-xs rounded bg-[var(--color-bg-sunken)] px-2 py-1.5 font-mono focus:outline-none`;

const labelClass =
  'text-[10px] font-mono uppercase tracking-wider text-[var(--color-text-faint)]';

/** The server sends these as clauses ("none of the calls …"); on their own line they are sentences. */
const sentence = (s: string): string => `${s.charAt(0).toUpperCase()}${s.slice(1)}.`;

function PricingPanel({ rows }: { rows: PricingRow[] }) {
  if (!rows.length) {
    return (
      <p className="text-[10px] font-mono text-[var(--color-text-faint)]">
        no pricing entries
      </p>
    );
  }
  return (
    <div className="relative overflow-x-auto" tabIndex={0} role="region" aria-label="Price table">
      <table className="w-full min-w-[32rem] text-[11px] font-mono">
        <thead>
          <tr className="text-[10px] uppercase tracking-wider text-[var(--color-text-faint)] border-b border-[var(--color-border)]">
            <th className="text-left px-3 py-1.5">model</th>
            <th className="text-right px-3 py-1.5">input / 1k tokens</th>
            <th className="text-right px-3 py-1.5">output / 1k tokens</th>
            <th className="text-right px-3 py-1.5">cache read / 1k tokens</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r.model} className="border-b border-[var(--color-border)] last:border-b-0">
              <td className="px-3 py-1.5 text-[var(--color-text)]">{r.model}</td>
              <td className="px-3 py-1.5 text-right text-[var(--color-text-muted)]">${r.input_price_per_1k_usd.toFixed(5)}</td>
              <td className="px-3 py-1.5 text-right text-[var(--color-text-muted)]">${r.output_price_per_1k_usd.toFixed(5)}</td>
              <td className="px-3 py-1.5 text-right text-[var(--color-text-muted)]">{r.cached_price_per_1k_usd == null ? 'not set' : `$${r.cached_price_per_1k_usd.toFixed(5)}`}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/** A withheld figure reads "unknown" — never `$0.0000`, which would say the calls were free. */
const fmtCount = (v: number | null | undefined): string => (v == null ? 'unknown' : v.toLocaleString());
const fmtUsd = (v: number | null | undefined): string => (v == null ? 'unknown' : `$${v.toFixed(4)}`);

function ReportPanel({ report }: { report: CostReport }) {
  const backendColor = report.ok
    ? 'text-[var(--color-status-success)] border-[color-mix(in_oklab,var(--color-status-success)_35%,transparent)]'
    : 'text-[var(--color-status-pending)] border-[color-mix(in_oklab,var(--color-status-pending)_35%,transparent)]';
  const notes = report.aggregate?.notes;
  const unreadable = report.totals?.unreadable_runs ?? notes?.unreadable_runs;
  const lowerBound = (notes?.cost_is_lower_bound || report.runs_with_capture_gaps) && report.totals?.cost_usd != null;
  return (
    <div className="space-y-3">
      <div className="flex items-center gap-2 flex-wrap">
        <span className={clsx('text-[10px] font-mono uppercase tracking-wider px-2 py-1 rounded border', backendColor)}>
          backend: {report.backend}
        </span>
        {report.clickhouse_url && (
          <span className="text-[10px] font-mono px-2 py-1 rounded border border-[var(--color-border)] text-[var(--color-text-muted)] truncate max-w-md">
            {report.clickhouse_url}
          </span>
        )}
        {report.reason && (
          <span className="text-[10px] font-mono px-2 py-1 rounded border border-[var(--color-border)] text-[var(--color-text-faint)]">
            {report.reason}
          </span>
        )}
      </div>

      <div className="grid grid-cols-3 gap-3">
        <div className="rounded border border-[var(--color-border)] bg-[var(--color-bg-sunken)] px-3 py-2">
          <p className={labelClass}>input tokens</p>
          <p className="text-lg font-mono font-bold text-[var(--color-text)]">{fmtCount(report.totals?.input_tokens)}</p>
        </div>
        <div className="rounded border border-[var(--color-border)] bg-[var(--color-bg-sunken)] px-3 py-2">
          <p className={labelClass}>completion tokens</p>
          <p className="text-lg font-mono font-bold text-[var(--color-text)]">{fmtCount(report.totals?.completion_tokens)}</p>
        </div>
        <div className="rounded border border-[var(--color-border)] bg-[var(--color-bg-sunken)] px-3 py-2">
          <p className={labelClass}>cost (USD)</p>
          <p className="text-lg font-mono font-bold text-[var(--color-text)]">{lowerBound ? '≥ ' : ''}{fmtUsd(report.totals?.cost_usd)}</p>
          {lowerBound && <p className="text-[10px] text-[var(--color-status-warning)]">lower bound</p>}
        </div>
      </div>

      {!!report.totals?.calls_without_tokens && (
        <p role="status" data-testid="cost-tokens-partial" className="text-xs text-[var(--color-status-warning)]">
          Token totals are lower bounds: {fmtCount(report.totals.calls_without_tokens)} call(s) did not report full usage.
        </p>
      )}

      <CaptureGapNotice source={report} />

      {report.aggregate && !report.aggregate.computable && (
        <p role="status" data-testid="cost-refusal" className="text-xs text-[var(--color-status-pending)]">
          {[report.aggregate.reason, report.aggregate.remedy].filter((s): s is string => !!s).map(sentence).join(' ')}
        </p>
      )}

      {unreadable ? (
        <PartNotice role="status" testId="cost-incomplete" shown="Partial total:">
          the model calls of {unreadable} run(s) could not be read and may not
          be counted.
        </PartNotice>
      ) : null}

      {notes?.unreadable_runs_checked === false && (
        <PartNotice role="status" testId="cost-unchecked" shown="These totals may be partial:">
          the server could not check for runs whose model calls
          could not be read.
        </PartNotice>
      )}

      {/* An unpriced call contributes $0.00 to the total. That is not a
          measurement that it was free, so the figure must not be shown bare —
          the token counts have their own note. A listed model may also have
          priced calls. */}
      {report.unpriced_models && report.unpriced_models.length > 0 && (
        <div className="rounded border border-[var(--color-status-warning)] bg-[var(--color-bg-sunken)] px-3 py-2 text-xs">
          <span className="font-mono uppercase tracking-wider text-[var(--color-status-warning)]">
            unpriced calls
          </span>
          <span className="ml-2 text-[var(--color-text-muted)]">
            {report.unpriced_models.join(', ')} — some or
            all calls of {report.unpriced_models.length === 1 ? 'this model' : 'these models'}{' '}
            are not in the cost total. That does not mean they were free: no
            established USD cost is available for them.
          </span>
        </div>
      )}

      {(report.by_model?.length ?? 0) > 0 && (() => {
        // Chart only when the backend really returned per-model rows — key
        // names differ per backend, so detect them instead of assuming.
        const sample = report.by_model[0];
        const x = ['model_id', 'model', 'model_name', 'name'].find(k => k in sample);
        const y = ['cost_usd', 'total_cost_usd', 'cost', 'input_tokens'].find(
          k => k in sample,
        );
        if (!x || !y) return null;
        return (
          <ReportChart
            spec={{
              kind: 'bar',
              x,
              y: [y],
              colors: ['#3987e5'],
              title: `cost by model (${y})`,
              requires_filters: [],
            }}
            rows={report.by_model}
            filters={{}}
          />
        );
      })()}

      <p className="text-[10px] text-[var(--color-text-faint)]">{report.note}</p>
    </div>
  );
}

export default function CostTab() {
  const [pricing, setPricing] = useState<PricingRow[]>([]);
  const [pricingSource, setPricingSource] = useState('');
  const [pricingErr, setPricingErr] = useState<string | null>(null);
  const runs = useRunIdSuggestions(200);

  const [runId, setRunId] = useState('');
  const [days, setDays] = useState(7);
  // The first report is read for no run and seven days.
  const asked = useAskedFor([runId.trim(), days], ['', 7]);
  const [answer, setReport] = useState<CostReport | null>(null);
  const report = asked.matches ? answer : null;
  const [loading, setLoading] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    api.costPricing()
      .then((r) => {
        setPricing(r.pricing);
        setPricingSource(r.source);
      })
      .catch((e) => setPricingErr(readFailureText(e)));
    // Default load: empty report (no run_id, last 7 days)
    api.costReport()
      .then(setReport)
      .catch((e) => setErr(readFailureText(e)));
  }, []);

  const refresh = useCallback(async () => {
    setLoading(true);
    setErr(null);
    // A failed run must not leave the previous run's (or window's) cost on screen.
    setReport(null);
    asked.remember();
    try {
      const r = await api.costReport({ run_id: runId.trim() || undefined, days });
      setReport(r);
    } catch (e) {
      setErr(readFailureText(e));
    } finally {
      setLoading(false);
    }
  }, [runId, days]);

  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between">
        <div>
          <h2 className="text-sm font-semibold text-[var(--color-text)]">LLM Cost Attribution</h2>
          <p className="text-[10px] text-[var(--color-text-faint)] mt-0.5">
            Per-run + per-model token usage and cost (cap-002 · ADR-0066)
          </p>
        </div>
        <div className="flex gap-1.5">
          {(['cap-002', 'ADR-0066', 'v0.19.0'] as const).map((label) => (
            <span
              key={label}
              className="text-[9px] font-mono uppercase tracking-wider px-1.5 py-0.5 rounded border border-[var(--color-border)] text-[var(--color-text-faint)]"
            >
              {label}
            </span>
          ))}
        </div>
      </div>

      <section className="rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-raised)] p-4 space-y-3">
        <h3 className="text-xs font-semibold text-[var(--color-text)]">Report</h3>

        <div className="grid grid-cols-3 gap-2 items-end">
          <div className="space-y-1 col-span-2">
            <label className={labelClass}>run_id (optional — empty = all runs)</label>
            <SuggestInput
              aria-label="Run ID (optional, empty means all runs)"
              value={runId}
              onChange={setRunId}
              suggestions={runs.values}
              placeholder="run_2026_..."
              className={inputClass + ' w-full'}
              onEnter={refresh}
            />
          </div>
          <div className="space-y-1">
            <label className={labelClass}>window (days)</label>
            <input
              aria-label="Window in days"
              type="number"
              min={1}
              max={365}
              value={days}
              onChange={(e) => setDays(Math.max(1, Math.min(365, Number(e.target.value) || 7)))}
              className={inputClass + ' w-full'}
            />
          </div>
        </div>

        <SuggestionsNotice what="run suggestions" suggestions={runs} />
        <button
          onClick={refresh}
          disabled={loading}
          className={clsx(
            'text-xs font-mono px-4 py-1.5 rounded border transition-colors',
            loading
              ? 'border-[var(--color-border)] text-[var(--color-text-faint)] cursor-not-allowed'
              : 'border-[var(--color-accent)] text-[var(--color-accent)] hover:bg-[var(--color-accent)] hover:text-[var(--color-accent-fg)]',
          )}
        >
          {loading ? 'loading…' : 'Run report'}
        </button>

        {runId.trim()
          ? <NoCliCommand>reports the cost of one run this way.</NoCliCommand>
          : <CliEquivalent command={novaCommand('nova cost report', { options: [['--since-days', String(days)]] })} note="needs ClickHouse" />}
        <OperationStatus busy={loading} name="Cost report" done={report != null && report.ok !== false} />
        {err && (
          <LoadError what="the cost report" error={err} />
        )}

        {report && <ReportPanel report={report} />}
      </section>

      <section className="rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-raised)] p-4 space-y-3">
        <h3 className="text-xs font-semibold text-[var(--color-text)]">Price Table</h3>
        <p className="text-[10px] text-[var(--color-text-faint)]">
          {pricingSource && <>Source: <span className="font-mono">{pricingSource}</span> · </>}estimates only
        </p>
        {pricingErr
          ? <LoadError what="the price table" error={pricingErr} />
          : <PricingPanel rows={pricing} />}
      </section>

      <section className="rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-raised)] p-4 space-y-3">
        <div>
          <h3 className="text-xs font-semibold text-[var(--color-text)]">Cost analytics tools</h3>
          <p className="text-[10px] text-[var(--color-text-faint)] mt-0.5">
            Spend attribution · agent fairness · token usage breakdown (ADR-0146 / ADR-0132)
          </p>
        </div>
        <CostToolsPanel />
      </section>
    </div>
  );
}
