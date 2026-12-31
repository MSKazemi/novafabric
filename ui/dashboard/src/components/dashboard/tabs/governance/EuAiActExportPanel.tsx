// EU AI Act Art.12 export panel (nova euaiact export, ADR-0076). Extracted
// verbatim from GovernanceTab.tsx (dashboard-modernization split).
import { useState } from 'react';
import { api } from '../../../../lib/api';
import CopyButton from '../../../ui/CopyButton';
import Badge from '../../../ui/primitives/Badge';
import { FIELD_EDGE } from '../../../../lib/fieldClass';
import { ErrorBox } from '../../helpers';
import OperationStatus from '@/components/ui/OperationStatus';
import CliEquivalent from '@/components/ui/CliEquivalent';
import { novaCommand, placeholder } from '@/lib/shell';

// Why an event type is only hinted at. A basis this page does not know is shown as sent.
const UNVERIFIED_BASIS: Record<string, string> = {
  stated_by_sender: 'stated by the sender, not observed by NovaFabric',
  tool_name: 'only the name of a tool suggests it',
};

export default function EuAiActExportPanel() {
  const [fromDate, setFromDate] = useState('');
  const [toDate, setToDate] = useState('');
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<{
    ok: boolean;
    records: Array<{
      run_id: string;
      created_at?: string;
      status?: string;
      logging_event_type?: string[];
      unverified_event_types?: Array<{ event_type: string; basis: string }>;
      not_examined?: string[];
      manifest_error?: string;
      capture_incomplete?: string;
    }>;
    incomplete_records?: number;
    skipped_directories?: {
      count: number; names: string[]; reason: string;
      damaged?: { count: number; names: string[] };
    };
    count: number;
    retention_months: number;
    log_retention_floor_months?: number;
    documentation_retention_months?: number | null;
    mode: string;
  } | null>(null);

  const skipped = result?.skipped_directories;
  const skippedUnnamed = skipped ? skipped.count - skipped.names.length : 0;

  const command = novaCommand('nova euaiact export', {
    options: [
      fromDate ? ['--from', fromDate] : null,
      toDate ? ['--to', toDate] : null,
      ['--capsules-dir', placeholder('capsule_dir')],
    ],
  });

  function handleExport() {
    setLoading(true);
    setError(null);
    setResult(null);
    api.euaiactExport(fromDate || undefined, toDate || undefined)
      .then(r => setResult(r))
      .catch(e => setError(e.message ?? String(e)))
      .finally(() => setLoading(false));
  }

  return (
    <section className="rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-raised)] p-4 space-y-4">
      <div className="flex items-start justify-between gap-2">
        <div>
          <h3 className="text-xs font-semibold text-[var(--color-text)]">EU AI Act Art.12 Export</h3>
          <p className="text-[10px] text-[var(--color-text-faint)] mt-0.5">
            Export record-keeping data — mirrors <code className="font-mono">nova euaiact export</code>
          </p>
        </div>
        <span className="text-2xs font-mono uppercase tracking-wider px-1.5 py-0.5 rounded border border-[var(--color-border)] text-[var(--color-text-faint)] shrink-0">
          ADR-0076
        </span>
      </div>

      <div className="flex flex-wrap gap-3 items-end">
        <div className="flex flex-col gap-1">
          <label className="text-[10px] text-[var(--color-text-faint)]">From (ISO 8601, optional)</label>
          <input
            aria-label="From (ISO 8601, optional)"
            type="text"
            placeholder="2026-01-01T00:00:00Z"
            value={fromDate}
            onChange={e => setFromDate(e.target.value)}
            className={`${FIELD_EDGE} text-xs rounded bg-[var(--color-bg-sunken)] px-2.5 py-1.5 font-mono focus:outline-none`}
          />
        </div>
        <div className="flex flex-col gap-1">
          <label className="text-[10px] text-[var(--color-text-faint)]">To (ISO 8601, optional)</label>
          <input
            aria-label="To (ISO 8601, optional)"
            type="text"
            placeholder="2026-12-31T23:59:59Z"
            value={toDate}
            onChange={e => setToDate(e.target.value)}
            className={`${FIELD_EDGE} text-xs rounded bg-[var(--color-bg-sunken)] px-2.5 py-1.5 font-mono focus:outline-none`}
          />
        </div>
        <button
          type="button"
          onClick={handleExport}
          disabled={loading}
          className="px-3 py-1.5 text-xs rounded border border-[var(--color-accent)] text-[var(--color-accent-on-tint)] bg-[color-mix(in_oklab,var(--color-accent)_10%,transparent)] hover:bg-[color-mix(in_oklab,var(--color-accent)_20%,transparent)] disabled:opacity-40 disabled:cursor-not-allowed transition-colors"
        >
          {loading ? 'Exporting…' : 'Export'}
        </button>
        <OperationStatus busy={loading} name="EU AI Act export" done={result != null} />
      </div>
      <CliEquivalent command={command} />

      {error && (
        <ErrorBox size="compact" message={error} />
      )}

      {result && (
        <div className="space-y-3">
          <div className="flex items-center justify-between">
            <span className="text-[10px] text-[var(--color-text-faint)]">
              {result.count} record{result.count !== 1 ? 's' : ''} · mode: <span className="font-mono">{result.mode}</span>
            </span>
            <CopyButton text={JSON.stringify(result, null, 2)} />
          </div>

          {result.incomplete_records != null && result.incomplete_records > 0 && (
            <div
              role="alert"
              className="text-xs text-[var(--color-status-failure)] border border-[color-mix(in_oklab,var(--color-status-failure)_25%,transparent)] rounded px-3 py-2"
            >
              {result.incomplete_records} record{result.incomplete_records !== 1 ? 's are' : ' is'} incomplete:
              an event type that is not listed may still have been recorded.
            </div>
          )}

          {skipped && skipped.count > 0 && (
            <div
              role="alert"
              className="text-xs text-[var(--color-status-failure)] border border-[color-mix(in_oklab,var(--color-status-failure)_25%,transparent)] rounded px-3 py-2 break-all"
            >
              {skipped.count} director{skipped.count !== 1 ? 'ies were' : 'y was'} skipped and{' '}
              {skipped.count !== 1 ? 'are' : 'is'} not in this export ({skipped.reason}):{' '}
              {skipped.names.join(', ')}
              {skippedUnnamed > 0 && ` and ${skippedUnnamed} more`}
              {skipped.damaged && (
                <div className="mt-1">
                  {skipped.damaged.count} of them may be damaged capsules (capsule records or a seal
                  but no capsule.yaml, or unreadable): {skipped.damaged.names.join(', ')}
                  {skipped.damaged.count > skipped.damaged.names.length &&
                    ` and ${skipped.damaged.count - skipped.damaged.names.length} more`}
                </div>
              )}
            </div>
          )}

          {result.records.length > 0 && (
            <div className="overflow-x-auto">
              <table className="w-full text-[10px] font-mono border-collapse">
                <thead>
                  <tr className="border-b border-[var(--color-border)]">
                    <th className="text-left py-1 pr-3 text-[var(--color-text-faint)] font-medium">run_id</th>
                    <th className="text-left py-1 pr-3 text-[var(--color-text-faint)] font-medium">created_at</th>
                    <th className="text-left py-1 pr-3 text-[var(--color-text-faint)] font-medium">status</th>
                    <th className="text-left py-1 text-[var(--color-text-faint)] font-medium">event types</th>
                  </tr>
                </thead>
                <tbody>
                  {result.records.map((rec, i) => (
                    <tr key={i} className="border-b border-[var(--color-border)] border-opacity-50 hover:bg-[var(--color-bg-sunken)]">
                      <td className="py-1 pr-3 text-[var(--color-text)]">{rec.run_id.slice(0, 24)}</td>
                      <td className="py-1 pr-3 text-[var(--color-text-faint)]">{rec.created_at}</td>
                      <td className="py-1 pr-3 text-[var(--color-text)]">
                        {rec.status}
                        {rec.capture_incomplete && (
                          <Badge tone="danger" className="ml-1">incomplete capture</Badge>
                        )}
                      </td>
                      <td className="py-1 text-[var(--color-text-faint)]">
                        {rec.logging_event_type?.join(', ')}
                        {rec.unverified_event_types?.map(hint => (
                          <div key={`${hint.event_type}:${hint.basis}`} className="text-[var(--color-status-warning)]">
                            not counted: {hint.event_type} ({UNVERIFIED_BASIS[hint.basis] ?? hint.basis})
                          </div>
                        ))}
                        {[rec.capture_incomplete, rec.manifest_error, ...(rec.not_examined ?? [])].filter(Boolean).map(note => (
                          <div key={note} className="text-[var(--color-status-failure)]">{note}</div>
                        ))}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}

          <p className="text-[10px] text-[var(--color-text-faint)]">
            {result.log_retention_floor_months != null
              ? `Log retention floor: ${result.log_retention_floor_months} months (Art. 19(1) / Art. 26(6))`
              : `Applied retention: ${result.retention_months} months`}
            {result.documentation_retention_months != null &&
              ` · Documentation horizon applied: ${result.documentation_retention_months} months (Art. 18(1), provider mode)`}
          </p>
        </div>
      )}
    </section>
  );
}
