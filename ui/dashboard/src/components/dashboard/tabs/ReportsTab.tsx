import { useState, useCallback, useEffect, useRef } from 'react';
import { useRetry } from '../../../lib/useRetry';
import { clsx } from 'clsx';
import { api, type AggregateVerdict } from '../../../lib/api';
import { isRefusal } from '../../../lib/freshness';
import AggregateRefusal from '../AggregateRefusal';
import ReportChart, { type ReportChartSpec } from '../ReportChart';
import '../../../styles/reports-print.css';
import { FIELD_EDGE } from '../../../lib/fieldClass';
import SealCountNotice, { type SealCounts } from '../../ui/SealCountNotice';
import { LoadFailedNotice } from '../../ui/SuggestionsNotice';
import { Loading } from '../helpers';
import LoadError from '../../ui/LoadError';
import EmptyState from '../../ui/EmptyState';
import { readFailureText } from '../../../lib/capabilityState';
import OperationStatus from '@/components/ui/OperationStatus';
import { useToast } from '../../../lib/ToastContext';
import { NoCliCommand } from '@/components/ui/CliEquivalent';

interface ReportDef {
  id: string;
  label: string;
  audience: 'Developer' | 'Ops' | 'Compliance' | 'Management';
  description: string;
  endpoint: string;
  filters: FilterDef[];
}

interface FilterDef {
  key: string;
  label: string;
  type: 'date' | 'text' | 'select';
  options?: string[];
}

const DATE_FILTERS: FilterDef[] = [
  { key: 'from', label: 'From', type: 'date' },
  { key: 'to',   label: 'To',   type: 'date' },
];

const CATALOG: ReportDef[] = [
  {
    id: 'run-history', label: 'Run History', audience: 'Developer',
    description: 'All captured runs filtered by date, status, or agent command.',
    endpoint: 'run-history',
    filters: [
      ...DATE_FILTERS,
      { key: 'status', label: 'Status', type: 'select', options: ['all', 'ok', 'error', 'failed'] },
      { key: 'agent',  label: 'Agent',  type: 'text' },
    ],
  },
  {
    id: 'eval-regression', label: 'Eval Regression', audience: 'Developer',
    description: 'Evaluation suite scores over time. Spot regressions across releases.',
    endpoint: 'eval-regression',
    filters: [...DATE_FILTERS, { key: 'suite', label: 'Suite name', type: 'text' }],
  },
  {
    id: 'capsule-compare', label: 'Capsule Compare', audience: 'Developer',
    description: 'Field-by-field comparison of two run capsules.',
    endpoint: 'capsule-compare',
    filters: [
      { key: 'run_a', label: 'Run A', type: 'text' },
      { key: 'run_b', label: 'Run B', type: 'text' },
    ],
  },
  {
    id: 'cost-burn', label: 'Cost Burn', audience: 'Ops',
    description: 'Model calls and token counts grouped by agent command.',
    endpoint: 'cost-burn',
    filters: DATE_FILTERS,
  },
  {
    id: 'throughput', label: 'Throughput', audience: 'Ops',
    description: 'Run count and success rate bucketed by time window.',
    endpoint: 'throughput',
    filters: [
      ...DATE_FILTERS,
      { key: 'resolution', label: 'Resolution', type: 'select', options: ['1h', '1d', '1w'] },
    ],
  },
  {
    id: 'evidence-inventory', label: 'Evidence Inventory', audience: 'Compliance',
    description: 'All evidence bundles with integrity verification status.',
    endpoint: 'evidence-inventory',
    filters: DATE_FILTERS,
  },
  {
    id: 'policy-audit', label: 'Policy Audit', audience: 'Compliance',
    description: 'Policy check results, violations, and remediation status.',
    endpoint: 'policy-audit',
    filters: [
      ...DATE_FILTERS,
      { key: 'policy_id', label: 'Policy ID', type: 'text' },
      { key: 'result',    label: 'Result',    type: 'select', options: ['', 'pass', 'fail', 'warn'] },
    ],
  },
  {
    id: 'seal-verification', label: 'Seal Verification', audience: 'Compliance',
    description: 'Seal proposal status across all capsules.',
    endpoint: 'seal-verification',
    filters: DATE_FILTERS,
  },
  {
    id: 'executive-summary', label: 'Executive Summary', audience: 'Management',
    description: 'High-level KPIs: total runs, success rate, model and tool call volumes.',
    endpoint: 'executive-summary',
    filters: DATE_FILTERS,
  },
  {
    id: 'release-comparison', label: 'Release Comparison', audience: 'Management',
    description: 'Compare eval scores between two NovaFabric version tags.',
    endpoint: 'release-comparison',
    filters: [
      { key: 'version_a', label: 'Version A', type: 'text' },
      { key: 'version_b', label: 'Version B', type: 'text' },
    ],
  },
  {
    id: 'alert-digest', label: 'Alert Digest', audience: 'Ops',
    description: 'Alert delivery outcomes from the audit log merged with emitted ops.* events.',
    endpoint: 'alert-digest',
    filters: DATE_FILTERS,
  },
  {
    id: 'api-key-inventory', label: 'API Key Inventory', audience: 'Compliance',
    description: 'Secret-free API-key inventory: owner, roles, expiry, last use, derived status.',
    endpoint: 'api-key-inventory',
    filters: [],
  },
  {
    id: 'dashboard-audit', label: 'Dashboard Audit', audience: 'Compliance',
    description: 'Recent dashboard mutations from the append-only audit log.',
    endpoint: 'dashboard-audit',
    filters: [{ key: 'action', label: 'Action', type: 'text' }],
  },
  {
    id: 'compliance-posture', label: 'Compliance Posture', audience: 'Management',
    description: 'Which elements of NovaFabric\'s own checklist for EU AI Act Annex IV one run capsule fills.',
    endpoint: 'compliance-posture',
    filters: [
      { key: 'run_id', label: 'Run ID', type: 'text' },
      { key: 'deployment_id', label: 'Deployment ID', type: 'text' },
    ],
  },
];

const AUDIENCES = ['Developer', 'Ops', 'Compliance', 'Management'] as const;

export default function ReportsTab() {
  const [selected, setSelected] = useState<ReportDef>(CATALOG[0]);
  const [filterValues, setFilterValues] = useState<Record<string, string>>({});
  const [rows, setRows] = useState<Record<string, unknown>[] | null>(null);
  const [columns, setColumns] = useState<string[]>([]);
  // Caveats the server sends with the rows (#276: the alert digest with alerting off).
  const [notes, setNotes] = useState<string[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [chartSpecs, setChartSpecs] = useState<Record<string, ReportChartSpec | null>>({});
  const [chartsError, setChartsError] = useState<string | null>(null);
  const charts = useRetry();
  // ADR-0234 D2 — a refused aggregate report is shown as its reason, not as "no data".
  const [verdict, setVerdict] = useState<AggregateVerdict | null>(null);
  const [seals, setSeals] = useState<SealCounts | null>(null);
  // Only the newest run may update the preview (another report may be selected by now).
  const latestRun = useRef(0);

  // Chart specs come from the server-side report registry — single source of
  // truth for which reports genuinely have a series (ADR-0200/0201).
  useEffect(() => {
    let cancelled = false;
    void api.reports
      .catalog()
      .then(cat => {
        if (cancelled) return;
        const specs: Record<string, ReportChartSpec | null> = {};
        for (const r of cat.reports) specs[r.report_id] = r.chart as ReportChartSpec | null;
        setChartSpecs(specs);
        setChartsError(null);
      })
      .catch((e: unknown) => {
        // An older server without /catalog has no charts to show; any other failure is said.
        if (cancelled || (e as { status?: unknown } | null)?.status === 404) return;
        setChartsError(e instanceof Error ? e.message : String(e));
      })
      .finally(charts.settled);
    return () => {
      cancelled = true;
    };
  }, [charts.attempt, charts.settled]);

  const clearPreview = useCallback(() => {
    setRows(null);
    setColumns([]);
    setNotes([]);
    setVerdict(null);
    setSeals(null);
  }, []);

  const { announce } = useToast();
  const failed = useCallback((e: unknown) => {
    // A refusal (401, 403): the rows of an earlier run may no longer be read, so they go.
    if (isRefusal(e)) clearPreview();
    setError(readFailureText(e));
  }, [clearPreview]);

  const selectReport = useCallback((def: ReportDef) => {
    setSelected(def);
    setFilterValues({});
    clearPreview();
    setError(null);
  }, [clearPreview]);

  const runReport = useCallback(async (def: ReportDef, filters: Record<string, string>) => {
    const ticket = ++latestRun.current;
    setLoading(true);
    setError(null);
    try {
      const result = await api.reports.fetch(def.endpoint, filters, 'json') as {
        columns: string[];
        rows: Record<string, unknown>[];
        count: number;
        aggregate?: AggregateVerdict;
        notes?: string[];
      } & SealCounts;
      if (ticket !== latestRun.current) return;
      setNotes(result.notes ?? []);
      setColumns(result.columns);
      setRows(result.rows);
      setVerdict(result.aggregate ?? null);
      setSeals(result);
    } catch (e) {
      if (ticket !== latestRun.current) return;
      failed(e);
    } finally {
      if (ticket === latestRun.current) setLoading(false);
    }
  }, [failed]);

  useEffect(() => {
    void runReport(selected, {});
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selected]);

  // A download shows nothing on the page, so its start and end are said.
  const download = useCallback(async (extension: 'csv' | 'json' | 'html' | 'pdf', read: () => Promise<Blob>) => {
    const name = `${extension.toUpperCase()} report`;
    announce(`${name}: in progress.`);
    try {
      const url = URL.createObjectURL(await read());
      const a = document.createElement('a');
      a.href = url; a.download = `${selected.id}.${extension}`; a.click();
      URL.revokeObjectURL(url);
      announce(`${name}: download started.`);
    } catch (e) {
      // The error box is an alert; the line that said "in progress" is cleared.
      announce('');
      failed(e);
    }
  }, [selected, failed, announce]);

  const downloadCsv = useCallback(() => download('csv', async () =>
    await api.reports.fetch(selected.endpoint, filterValues, 'csv') as Blob,
  ), [download, selected, filterValues]);

  const downloadJson = useCallback(() => download('json', async () => {
    const result = await api.reports.fetch(selected.endpoint, filterValues, 'json') as {
      columns: string[]; rows: Record<string, unknown>[]; count: number;
    };
    return new Blob([JSON.stringify(result.rows, null, 2)], { type: 'application/json' });
  }), [download, selected, filterValues]);

  const printPage = useCallback(() => { window.print(); }, []);

  // A 501 carries the WeasyPrint install hint verbatim, which the error box shows.
  const downloadArtifact = useCallback((format: 'html' | 'pdf') => download(format, () =>
    api.reports.export(selected.endpoint, filterValues, format),
  ), [download, selected, filterValues]);

  return (
    <div className="flex max-sm:flex-col sm:h-full gap-0 rounded-lg border border-[var(--color-border)] overflow-hidden bg-[var(--color-bg-raised)]" style={{ minHeight: 520 }}>

      {/* Left — catalog */}
      <aside className="w-full max-sm:max-h-44 border-b sm:w-44 sm:border-b-0 shrink-0 sm:border-r border-[var(--color-border)] bg-[var(--color-bg-sunken)] overflow-y-auto no-print">
        {AUDIENCES.map(audience => (
          <div key={audience}>
            <div className="px-3 pt-3 pb-0.5 text-[9px] font-semibold uppercase tracking-widest text-[var(--color-text-faint)] select-none">
              {audience}
            </div>
            {CATALOG.filter(r => r.audience === audience).map(def => (
              <button
                key={def.id}
                type="button"
                onClick={() => selectReport(def)}
                aria-current={selected.id === def.id ? 'true' : undefined}
                className={clsx(
                  'w-full text-left px-3 py-2 text-xs transition-colors',
                  selected.id === def.id
                    ? 'bg-[var(--color-bg-raised)] text-[var(--color-text)]'
                    : 'text-[var(--color-text-muted)] hover:bg-[var(--color-bg-raised)] hover:text-[var(--color-text)]',
                )}
              >
                <span className="font-medium">{def.label}</span>
              </button>
            ))}
          </div>
        ))}
      </aside>

      {/* Right — config + preview */}
      <section className="flex-1 min-w-0 flex flex-col overflow-hidden nova-report-print">

        {/* Header */}
        <header className="flex flex-wrap items-center justify-between gap-x-4 gap-y-2 px-4 py-3 border-b border-[var(--color-border)] bg-[var(--color-bg-raised)] shrink-0 no-print">
          <div className="min-w-0 grow basis-48">
            <h2 className="text-sm font-semibold text-[var(--color-text)]">{selected.label}</h2>
            <p className="text-xs text-[var(--color-text-faint)] mt-0.5">{selected.description}</p>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              onClick={downloadCsv}
              className="px-2.5 py-1 rounded border border-[var(--color-border)] text-xs text-[var(--color-text-muted)] hover:text-[var(--color-text)] hover:border-[var(--color-border-strong)] transition-colors"
            >CSV</button>
            <button
              type="button"
              onClick={downloadJson}
              className="px-2.5 py-1 rounded border border-[var(--color-border)] text-xs text-[var(--color-text-muted)] hover:text-[var(--color-text)] hover:border-[var(--color-border-strong)] transition-colors"
            >JSON</button>
            <button
              type="button"
              onClick={() => void downloadArtifact('html')}
              title="Self-contained HTML report with embedded chart"
              className="px-2.5 py-1 rounded border border-[var(--color-border)] text-xs text-[var(--color-text-muted)] hover:text-[var(--color-text)] hover:border-[var(--color-border-strong)] transition-colors"
            >HTML</button>
            <button
              type="button"
              onClick={() => void downloadArtifact('pdf')}
              title="PDF report (requires the optional WeasyPrint extra server-side)"
              className="px-2.5 py-1 rounded border border-[var(--color-border)] text-xs text-[var(--color-text-muted)] hover:text-[var(--color-text)] hover:border-[var(--color-border-strong)] transition-colors"
            >PDF</button>
            <button
              type="button"
              onClick={printPage}
              className="px-2.5 py-1 rounded border border-[var(--color-border)] text-xs text-[var(--color-text-muted)] hover:text-[var(--color-text)] hover:border-[var(--color-border-strong)] transition-colors"
            >Print</button>
            <button
              type="button"
              onClick={() => void runReport(selected, filterValues)}
              disabled={loading}
              className="px-3 py-1 rounded bg-[var(--color-accent)] text-[var(--color-accent-fg)] text-xs font-medium whitespace-nowrap hover:bg-[var(--color-accent-hover)] transition-colors disabled:opacity-50"
            >
              {loading ? 'Loading…' : 'Run report'}
            </button>
            <OperationStatus busy={loading} name="Report" done={rows != null && !error} />
            <NoCliCommand>produces these catalog reports.</NoCliCommand>
          </div>
        </header>

        {/* Filters */}
        <div className="flex items-center gap-3 px-4 py-2.5 border-b border-[var(--color-border)] bg-[var(--color-bg)] shrink-0 flex-wrap no-print">
          {selected.filters.map(f => (
            <label key={f.key} className="flex items-center gap-1.5 text-xs">
              <span className="text-[var(--color-text-faint)] shrink-0">{f.label}</span>
              {f.type === 'select' ? (
                <select
                  value={filterValues[f.key] ?? ''}
                  onChange={e => setFilterValues(p => ({ ...p, [f.key]: e.target.value }))}
                  className={`${FIELD_EDGE} rounded bg-[var(--color-bg-sunken)] px-1.5 py-0.5 text-xs text-[var(--color-text)] focus:outline-none`}
                >
                  {(f.options ?? []).map(o => <option key={o} value={o}>{o || 'any'}</option>)}
                </select>
              ) : (
                <input
                  type={f.type === 'date' ? 'date' : 'text'}
                  value={filterValues[f.key] ?? ''}
                  onChange={e => setFilterValues(p => ({ ...p, [f.key]: e.target.value }))}
                  className={`${FIELD_EDGE} rounded bg-[var(--color-bg-sunken)] px-1.5 py-0.5 text-xs font-mono text-[var(--color-text)] focus:outline-none w-32`}
                  placeholder={f.type === 'date' ? 'YYYY-MM-DD' : ''}
                />
              )}
            </label>
          ))}
        </div>

        {/* Print-only header */}
        <div className="print-header" style={{ display: 'none' }}>
          <h1>{selected.label}</h1>
          <p>NovaFabric · Generated {new Date().toISOString()}</p>
        </div>

        {/* Preview table */}
        <div className="flex-1 overflow-auto p-4">
          {error && (
            <LoadError what="the report" error={error} />
          )}
          {!error && rows === null && !loading && (
            <p className="text-xs text-[var(--color-text-faint)]">Select filters and run the report.</p>
          )}
          {loading && (
            <Loading />
          )}
          {!loading && notes.length > 0 && (
            <div
              role="note"
              aria-label="About these rows"
              className="mb-3 rounded border border-[color-mix(in_oklab,var(--color-status-pending)_35%,transparent)] bg-[var(--color-pending-tint)] px-3 py-2 text-xs text-[var(--color-text-muted)]"
            >
              {notes.map(n => <p key={n}>{n}</p>)}
            </div>
          )}
          {!loading && <SealCountNotice source={seals} />}
          {!loading && verdict && !verdict.computable && (
            <AggregateRefusal verdict={verdict} testId="report-refusal" />
          )}
          {!loading && rows !== null && rows.length === 0 && !(verdict && !verdict.computable) && (
            <EmptyState variant="inline" message={notes.length > 0 ? 'No rows.' : 'No data matches the current filters.'} />
          )}
          {!loading && rows !== null && rows.length > 0 && (
            <>
              <LoadFailedNotice
                what="the report charts"
                effect="Whether this report has a chart is unknown; the rows below are complete without it."
                error={chartsError}
                retrying={charts.retrying}
                onRetry={charts.retry}
              />
              {chartSpecs[selected.id] && (
                <ReportChart
                  spec={chartSpecs[selected.id] as ReportChartSpec}
                  rows={rows}
                  filters={filterValues}
                />
              )}
              <div className="overflow-x-auto" tabIndex={0} role="region" aria-label="Report rows">
                <table className="w-full text-xs border-collapse">
                  <thead>
                    <tr>
                      {columns.map(c => (
                        <th key={c} className="text-left px-2 py-1.5 border-b border-[var(--color-border)] text-[var(--color-text-faint)] font-medium text-[9px] uppercase tracking-wider whitespace-nowrap">
                          {c}
                        </th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {rows.slice(0, 200).map((row, i) => (
                      <tr key={i} className="hover:bg-[var(--color-bg-raised)] transition-colors">
                        {columns.map(c => (
                          <td key={c} className="px-2 py-1.5 border-b border-[var(--color-border)]/40 text-[var(--color-text-muted)] font-mono whitespace-nowrap max-w-[240px] truncate">
                            {c === 'regression' && row.evaluated === false
                              ? <span className="text-[var(--color-text-faint)]">not evaluated</span>
                              : row[c] === null || row[c] === undefined
                              ? <span className="text-[var(--color-text-faint)]">—</span>
                              : typeof row[c] === 'boolean'
                                ? <span className={row[c] ? 'text-[var(--color-status-success)]' : 'text-[var(--color-status-failure)]'}>{String(row[c])}</span>
                                : String(row[c])}
                          </td>
                        ))}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              <p className="mt-2 text-[10px] text-[var(--color-text-faint)]">
                {rows.length} row{rows.length !== 1 ? 's' : ''}{rows.length > 200 ? ' (showing first 200)' : ''}
              </p>
            </>
          )}
        </div>
      </section>
    </div>
  );
}
