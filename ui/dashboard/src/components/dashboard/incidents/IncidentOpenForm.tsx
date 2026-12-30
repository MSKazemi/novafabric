/**
 * The "open an incident" form (`POST /api/incidents`, i.e. `nova incident open`).
 *
 * One form for both places that open an incident: the Incidents tab, and the
 * alert triage panel's "Open incident from this alert" dialog (#276). From an
 * alert, the run the alert claims is prefilled and marked unverified with the
 * same wording the triage panel uses — the operator decides whether to keep it.
 * The server writes a dashboard-audit record for every attempt.
 */
import { useId, useState } from 'react';
import { api, type IncidentView } from '../../../lib/api';
import { useMutation } from '../../../lib/useMutation';
import ActionButton from '../../ui/ActionButton';
import Badge from '../../ui/primitives/Badge';
import { isSafeRunId } from '../triage/triageModel';
import { FIELD_EDGE } from '../../../lib/fieldClass';
import CliEquivalent from '@/components/ui/CliEquivalent';
import { novaCommand, orPlaceholder } from '../../../lib/shell';

export const SEVERITIES = ['critical', 'high', 'medium', 'low'] as const;

export type IncidentOpenArgs = Parameters<typeof api.incidentOpen>[0];
export type IncidentOpenResult = Awaited<ReturnType<typeof api.incidentOpen>>;

export interface IncidentOpenFormProps {
  /** Called with the new incident once the server has opened it. */
  onOpened: (incident: IncidentView | undefined) => void;
  /** Prefilled title (editable). */
  initialTitle?: string;
  /** A run the source record claims; prefilled and marked unverified. */
  claimedRun?: { runId: string; caveat: string } | null;
  /** Injected for tests; defaults to the dashboard API client. */
  submit?: (args: IncidentOpenArgs) => Promise<IncidentOpenResult>;
}

const fieldLabel = 'flex flex-col gap-1 text-[10px] text-[var(--color-text-faint)]';
const inputClass = `${FIELD_EDGE} px-2 py-1 text-xs rounded bg-[var(--color-bg)] text-[var(--color-text)]`;

export default function IncidentOpenForm({
  onOpened,
  initialTitle = '',
  claimedRun = null,
  submit = api.incidentOpen,
}: IncidentOpenFormProps) {
  const ids = { run: useId(), runNote: useId(), runError: useId(), error: useId() };
  const [title, setTitle] = useState(initialTitle);
  const [classification, setClassification] = useState('');
  const [severity, setSeverity] = useState<string>('high');
  const [occurredAt, setOccurredAt] = useState('');
  const [runId, setRunId] = useState(claimedRun?.runId ?? '');

  const run = runId.trim();
  const runInvalid = run !== '' && !isSafeRunId(run);
  const showsClaim = claimedRun !== null && run === claimedRun.runId;

  const open = useMutation(
    () => submit({
      title: title.trim(),
      classification: classification.trim(),
      severity,
      occurred_at: occurredAt || undefined,
      run_ids: run ? [run] : undefined,
    }),
    {
      successMessage: 'Incident opened',
      onSuccess: (r) => {
        setTitle(''); setClassification(''); setOccurredAt(''); setRunId('');
        onOpened(r.incident);
      },
    },
  );

  const describedBy = [showsClaim ? ids.runNote : null, runInvalid ? ids.runError : null].filter(Boolean).join(' ');

  return (
    <form
      className="space-y-2"
      aria-describedby={open.error ? ids.error : undefined}
      onSubmit={(e) => {
        e.preventDefault();
        if (title.trim() && classification.trim() && !runInvalid && !open.pending) void open.run();
      }}
    >
      <div className="grid grid-cols-1 md:grid-cols-2 gap-2">
        <label className={fieldLabel}>
          Title
          <input value={title} onChange={(e) => setTitle(e.target.value)} required className={inputClass} />
        </label>
        <label className={fieldLabel}>
          Classification
          <input value={classification} onChange={(e) => setClassification(e.target.value)} required placeholder="e.g. critical_infrastructure_disruption" className={`${inputClass} font-mono`} />
        </label>
        <label className={fieldLabel}>
          Severity
          <select value={severity} onChange={(e) => setSeverity(e.target.value)} className={inputClass}>
            {SEVERITIES.map((s) => <option key={s} value={s}>{s}</option>)}
          </select>
        </label>
        <label className={fieldLabel}>
          Occurred at (ISO, optional)
          <input value={occurredAt} onChange={(e) => setOccurredAt(e.target.value)} placeholder="2026-06-19T12:00:00Z" className={`${inputClass} font-mono`} />
        </label>
        <div className="md:col-span-2 flex flex-col gap-1">
          <label htmlFor={ids.run} className="text-[10px] text-[var(--color-text-faint)]">
            Linked run id (optional)
          </label>
          <input
            id={ids.run}
            value={runId}
            onChange={(e) => setRunId(e.target.value)}
            aria-describedby={describedBy || undefined}
            aria-invalid={runInvalid || undefined}
            className={`${inputClass} font-mono`}
          />
          {showsClaim && (
            <div
              id={ids.runNote}
              role="note"
              aria-label="Run claim, not verified"
              className="rounded border border-[color-mix(in_oklab,var(--color-status-pending)_45%,transparent)] bg-[var(--color-pending-tint)] px-2 py-1.5 space-y-1 text-[11px]"
            >
              <p className="text-[var(--color-text)]">
                <Badge tone="pending">not verified</Badge>{' '}
                Prefilled from the alert&apos;s claimed run <code className="font-mono">{claimedRun.runId}</code>.
              </p>
              <p className="text-[var(--color-text-muted)]">{claimedRun.caveat}</p>
            </div>
          )}
          {runInvalid && (
            <p id={ids.runError} className="text-[11px] text-[var(--color-status-failure)]">
              Not a plain run id — use letters, digits and . _ : @ - only.
            </p>
          )}
        </div>
      </div>
      {open.error && (
        <p id={ids.error} role="alert" className="text-[11px] text-[var(--color-status-failure)]">
          The incident was not opened: {open.error}
        </p>
      )}
      <ActionButton
        onClick={() => open.run()}
        pending={open.pending}
        disabled={!title.trim() || !classification.trim() || runInvalid}
        variant="primary"
      >
        Open incident
      </ActionButton>
      <CliEquivalent command={novaCommand('nova incident open', {
        options: [
          ['--title', orPlaceholder(title.trim(), 'title')],
          ['--classification', orPlaceholder(classification.trim(), 'classification')],
          ['--severity', severity],
          ['--occurred-at', orPlaceholder(occurredAt, 'occurred_at')],
          run && !runInvalid ? ['--run-id', run] : null,
        ],
      })} />
    </form>
  );
}
