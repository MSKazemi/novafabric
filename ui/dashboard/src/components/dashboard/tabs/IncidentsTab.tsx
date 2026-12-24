/**
 * Incidents — EU AI Act Art. 73 deadline clock (nova incident).
 *   open / list / status / export, with a live countdown to the nearest
 *   reporting obligation. A status change is previewed and confirmed first (#276). Deadline outputs are operational aids, not legal
 *   advice (ADR-0088).
 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { api, type IncidentView } from '../../../lib/api';
import { useMutation } from '../../../lib/useMutation';
import { useUrlState } from '../../../lib/useUrlState';
import TabShell from './TabShell';
import DataTable, { type Column } from '../../ui/DataTable';
import ActionButton from '../../ui/ActionButton';
import Button from '../../ui/primitives/Button';
import ConfirmDialog from '../../ui/ConfirmDialog';
import EmptyState from '../../ui/EmptyState';
import TriagePanel from '../triage/TriagePanel';
import { incidentTriage } from '../triage/triageModel';
import IncidentOpenForm from '../incidents/IncidentOpenForm';
import { transitionPreview, type IncidentTarget } from '../incidents/transitionPreview';
import { INCIDENTS_QUERY, incidentWindow } from '../incidents/incidentWindow';
import { ActionGateNotes, useActionAvailability } from '../../ui/ActionGateNote';
import { FEATURE_CAPABILITY } from '../../../lib/featureGate';

const NEXT_STATUS: Record<string, IncidentTarget | null> = { open: 'reported', reported: 'closed', closed: null };

/** Human countdown from now to an ISO deadline. */
function countdown(deadlineIso: string, nowMs: number): { text: string; overdue: boolean } {
  const secs = (new Date(deadlineIso).getTime() - nowMs) / 1000;
  const overdue = secs < 0;
  const a = Math.abs(secs);
  const d = Math.floor(a / 86400);
  const h = Math.floor((a % 86400) / 3600);
  const m = Math.floor((a % 3600) / 60);
  const text = d > 0 ? `${d}d ${h}h` : h > 0 ? `${h}h ${m}m` : `${m}m`;
  return { text: overdue ? `${text} overdue` : text, overdue };
}

function sevColor(sev: string): string {
  return sev === 'critical' || sev === 'high' ? 'var(--color-status-failure)'
    : sev === 'medium' ? 'var(--color-accent)' : 'var(--color-text-muted)';
}

export default function IncidentsTab({ onCountChange }: { onCountChange?: (n: number) => void }) {
  const [incidents, setIncidents] = useState<IncidentView[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  // Set only when the server returned the newest incidents and not all of them.
  const [total, setTotal] = useState<number | null>(null);
  // What the last successful read covered; null until one answered.
  const [covers, setCovers] = useState<string | null>(null);
  // Follow the scope the server reports for this credential; the server still decides each request.
  const openGate = useActionAvailability(FEATURE_CAPABILITY.incidentCreate);
  const transitionGate = useActionAvailability(FEATURE_CAPABILITY.incidentTransition);
  const [now, setNow] = useState(() => Date.now());
  const [showForm, setShowForm] = useState(false);
  // Issue #276: the incident whose triage panel is open (read-only drill-down).
  const [triage, setTriage] = useState<IncidentView | null>(null);
  // Stable, so the 30 s clock's re-render does not re-run the drawer's focus trap.
  const closeTriage = useCallback(() => setTriage(null), []);

  // `?incident=<id>` (the command palette) opens that incident's triage panel once it is listed.
  const [incidentParam, setIncidentParam] = useUrlState('incident', '');
  useEffect(() => {
    const asked = incidents.find((i) => i.id === incidentParam);
    if (!asked) return;
    setTriage(asked);
    setIncidentParam('');
  }, [incidents, incidentParam, setIncidentParam]);

  const load = useCallback(() => {
    setLoading(true);
    setError(null);
    api.incidentList()
      .then((r) => {
        // The server answers a failed store read with HTTP 200, ok:false and an empty
        // list: that is not "No incidents recorded", and not 0 open in the sidebar.
        if (r.ok === false) {
          setError(r.error || 'the server reported a failure listing incidents');
          return;
        }
        const list = r.incidents ?? [];
        setIncidents(list);
        // Older incidents past the server's cap are not returned: say so.
        const page = r as { total?: unknown; truncated?: unknown };
        setTotal(page.truncated === true && typeof page.total === 'number' ? page.total : null);
        setCovers(incidentWindow(list, page, Date.now()));
        onCountChange?.(list.filter((i) => i.status !== 'closed').length);
      })
      .catch((e) => setError(e instanceof Error ? e.message : String(e)))
      .finally(() => setLoading(false));
  }, [onCountChange]);
  useEffect(load, [load]);

  // Live clock: re-render the countdowns every 30s.
  useEffect(() => {
    const t = setInterval(() => setNow(Date.now()), 30_000);
    return () => clearInterval(t);
  }, []);

  // The list is read again after a refusal too: the row must show what the server holds.
  const transition = useMutation(
    (id: string, to: string, from: string) => api.incidentTransition(id, to, from),
    { successMessage: 'Incident advanced', onSuccess: load, onError: load },
  );
  // #276: the change awaiting confirmation. The dialog is rendered outside the table, whose
  // transformed rows would clip it.
  const [confirming, setConfirming] = useState<{ incident: IncidentView; to: IncidentTarget } | null>(null);
  const preview = confirming && transitionPreview(confirming.incident, confirming.to);
  // #280: the pressed button is disabled while the change runs (and is gone once closed), which
  // drops keyboard focus to <body>; put it back on the same row.
  const refocusRow = useRef<string | null>(null);
  useEffect(() => {
    if (loading || transition.pending || refocusRow.current === null) return;
    const id = refocusRow.current;
    refocusRow.current = null;
    if (document.activeElement && document.activeElement !== document.body) return;
    Array.from(document.querySelectorAll<HTMLElement>('[data-incident-triage]'))
      .find((el) => el.dataset.incidentTriage === id)
      ?.focus();
  }, [loading, transition.pending]);
  const confirmTransition = () => {
    if (!confirming) return;
    refocusRow.current = confirming.incident.id;
    void transition.run(confirming.incident.id, confirming.to, confirming.incident.status);
    setConfirming(null);
  };
  const exportInc = useMutation(
    (id: string, fmt: 'aim' | 'nis2') => api.incidentExport(id, fmt),
    { silentSuccess: true },
  );

  const columns = useMemo<Column<IncidentView>[]>(() => [
    { key: 'title', header: 'Title', className: 'flex-1', sortValue: (r) => r.title,
      render: (r) => (
        <div className="min-w-0">
          <div className="truncate text-[var(--color-text)]" title={r.title}>{r.title}</div>
          <div className="text-[10px] font-mono text-[var(--color-text-faint)] truncate">{r.classification}</div>
        </div>
      ) },
    { key: 'severity', header: 'Severity', className: 'w-20',
      render: (r) => <span className="text-[10px] uppercase font-mono" style={{ color: sevColor(r.severity) }}>{r.severity}</span> },
    { key: 'status', header: 'Status', className: 'w-20', sortValue: (r) => r.status,
      render: (r) => <span className="text-[10px] uppercase font-mono text-[var(--color-text-muted)]">{r.status}</span> },
    { key: 'deadline', header: 'Art.73 deadline', className: 'w-48', sortValue: (r) => r.nearest_deadline ?? '',
      render: (r) => {
        if (!r.nearest_deadline) return <span className="text-[10px] text-[var(--color-text-faint)]">—</span>;
        const obligation = r.nearest_obligation?.replace('art73_', 'Art.73 ');
        // The live urgency countdown only makes sense while reporting is still
        // pending (status=open). Once reported/closed the obligation is no
        // longer an action item — show a static "filed" marker, not a ticker.
        if (r.status !== 'open') {
          return (
            <span className="text-[10px] font-mono text-[var(--color-text-faint)]">
              ✓ filed<span className="ml-1">{obligation}</span>
            </span>
          );
        }
        const c = countdown(r.nearest_deadline, now);
        return (
          <span className="text-[10px] font-mono" style={{ color: c.overdue ? 'var(--color-status-failure)' : 'var(--color-text)' }}>
            {c.overdue ? '⚠ ' : '⏱ '}{c.text}
            <span className="text-[var(--color-text-faint)] ml-1">{obligation}</span>
          </span>
        );
      } },
  ], [now]);

  return (
    <TabShell
      title="Incidents"
      subtitle="EU AI Act Art. 73 serious-incident records with a live reporting-deadline clock."
      cli={['nova incident open', 'nova incident list', 'nova incident status', 'nova incident export']}
      help="The clock anchors to awareness (or occurrence). Deadlines: 15 days standard (Art.73(2)), 10 days for death (73(4)), 2 days for widespread/critical-infra (73(3)). Operational aid, not legal advice. A status change (→ reported, → closed) is previewed and confirmed first, and cannot be undone. Triage (per row, experimental) opens a read-only panel: linked runs, a timeline, and copyable next commands; it runs nothing."
      actions={
        <>
          <ActionButton onClick={load} variant="ghost" size="sm">Refresh</ActionButton>
          <ActionButton
            onClick={() => setShowForm((v) => !v)}
            disabled={!openGate.enabled && !showForm}
            variant="primary"
            size="sm"
          >
            {showForm ? 'Cancel' : 'Open incident'}
          </ActionButton>
        </>
      }
    >
      {showForm && (
        <section className="rounded border border-[var(--color-border)] p-4 space-y-2">
          <h3 className="text-xs font-semibold text-[var(--color-text-muted)] uppercase tracking-wider">New incident</h3>
          <IncidentOpenForm onOpened={() => { setShowForm(false); load(); }} />
        </section>
      )}

      <ActionGateNotes id="incident-gates" gates={[openGate, transitionGate]} />

      {!error && !loading && covers !== null && (
        <p data-testid="incident-source" className="text-[11px] font-mono text-[var(--color-text-muted)]">
          Source: <code>{INCIDENTS_QUERY}</code>. {covers}
        </p>
      )}

      {!error && !loading && total !== null && (
        <p className="text-xs text-[var(--color-text-faint)]">
          Showing the newest {incidents.length} of {total} incidents; the open count covers only these.
        </p>
      )}

      {!error && !loading && incidentParam && !incidents.some((i) => i.id === incidentParam) && (
        <p role="status" className="text-xs text-[var(--color-status-failure)]">
          Incident <code className="font-mono break-all">{incidentParam}</code> is not in this list. Refresh to read it again.
        </p>
      )}

      {transition.error && (
        <p role="alert" data-testid="transition-error" className="text-xs text-[var(--color-status-failure)]">
          Status not changed: {transition.error}
        </p>
      )}

      <DataTable
        columns={columns}
        rows={incidents}
        rowKey={(r) => r.id}
        // Rows stay while the list is read again, so keyboard focus is not thrown away.
        loading={loading && incidents.length === 0}
        error={error}
        onRetry={load}
        empty={<EmptyState message="No incidents recorded." cliCommand="nova incident open --title …" />}
        minWidth={880}
        rowActionsClassName="w-60"
        rowActions={(r) => {
          const next = NEXT_STATUS[r.status];
          return (
            <>
              <Button onClick={() => setTriage(r)} size="sm" variant="ghost" aria-label={`Triage incident ${r.title}`} data-incident-triage={r.id}>Triage</Button>
              {next && (
                <Button
                  onClick={() => setConfirming({ incident: r, to: next })}
                  pending={transition.pending}
                  disabled={!transitionGate.enabled}
                  aria-describedby={transitionGate.enabled ? undefined : 'incident-gates'}
                  size="sm"
                  aria-haspopup="dialog"
                >→ {next}</Button>
              )}
              <ActionButton onClick={() => exportInc.run(r.id, 'aim')} pending={exportInc.pending} size="sm" variant="ghost">AIM</ActionButton>
              <ActionButton onClick={() => exportInc.run(r.id, 'nis2')} pending={exportInc.pending} size="sm" variant="ghost">NIS2</ActionButton>
            </>
          );
        }}
      />

      {exportInc.result?.report && (
        <section className="rounded border border-[var(--color-border)] p-3">
          <div className="text-[10px] uppercase tracking-wider text-[var(--color-text-faint)] mb-1">Exported report ({exportInc.result.format})</div>
          <pre className="whitespace-pre-wrap font-mono text-[10px] text-[var(--color-text-muted)] max-h-72 overflow-auto">{JSON.stringify(exportInc.result.report, null, 2)}</pre>
        </section>
      )}
      {preview && confirming && (
        <ConfirmDialog
          title={preview.title}
          confirmLabel={preview.confirmLabel}
          tone={confirming.to === 'closed' ? 'danger' : 'default'}
          onConfirm={confirmTransition}
          onCancel={() => setConfirming(null)}
          body={
            <>
              <p>
                <span className="text-[var(--color-text)]">{confirming.incident.title}</span>{' '}
                <code className="font-mono break-all">{confirming.incident.id}</code>:{' '}
                <strong className="font-mono">{preview.change}</strong>
              </p>
              <p>{preview.effect}</p>
              <p>
                This cannot be undone: the status only moves forward. The server requires the operate
                scope, refuses otherwise, and records the attempt in the dashboard audit log.
              </p>
              <p>
                Request: <code className="font-mono break-all">{preview.request}</code>
              </p>
              <p>
                {preview.command && (
                  <>
                    Terminal: <code className="font-mono break-all">{preview.command}</code>.{' '}
                  </>
                )}
                {preview.commandNote}
              </p>
            </>
          }
        />
      )}
      {triage && <TriagePanel model={incidentTriage(triage, now)} onClose={closeTriage} />}
    </TabShell>
  );
}
