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
import { useToast } from '../../../lib/ToastContext';
import Button from '../../ui/primitives/Button';
import ConfirmDialog from '../../ui/ConfirmDialog';
import EmptyState from '../../ui/EmptyState';
import TriagePanel from '../triage/TriagePanel';
import { incidentTriage } from '../triage/triageModel';
import IncidentOpenForm from '../incidents/IncidentOpenForm';
import { transitionPreview, type IncidentTarget } from '../incidents/transitionPreview';
import { INCIDENTS_QUERY, incidentWindow } from '../incidents/incidentWindow';
import { countdown } from '../incidents/countdown';
import StateBadge, { DataStateBadge } from '../triage/StateBadge';
import { filingState, incidentState } from '../triage/recordState';
import { isRefusal, refusalText } from '../../../lib/freshness';
import { ActionGateNotes, useActionAvailability } from '../../ui/ActionGateNote';
import LoadError from '../../ui/LoadError';
import { FEATURE_CAPABILITY } from '../../../lib/featureGate';
import { FIELD_EDGE } from '../../../lib/fieldClass';
import PartNotice from '../../ui/PartNotice';
import { useOutage } from '../../../lib/useOutage';
import { openIncidentBadge } from '../incidents/openBadge';
import { useSpokenEnd } from '@/components/ui/useStartAnnouncement';

const NEXT_STATUS: Record<string, IncidentTarget | null> = { open: 'reported', reported: 'closed', closed: null };

function sevColor(sev: string): string {
  return sev === 'critical' || sev === 'high' ? 'var(--color-status-failure)'
    : sev === 'medium' ? 'var(--color-status-warning)' : 'var(--color-text-muted)';
}

/** `onCountChange(undefined)` withdraws the open count: the last read did not establish one.
 * A string ("3+") is a lower bound, from a capped list. */
export default function IncidentsTab({ onCountChange, serverReachable = true }: {
  onCountChange?: (n: number | string | undefined) => void;
  serverReachable?: boolean;
}) {
  const [incidents, setIncidents] = useState<IncidentView[]>([]);
  const [loading, setLoading] = useState(true);
  // Why the last read failed; cleared only by a read that succeeds, so kept rows stay marked stale.
  const [failure, setFailure] = useState<string | null>(null);
  // True unless the server said the list it returned is all of it.
  const [incomplete, setIncomplete] = useState(false);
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
  // The record of one incident by its id (`nova incident status <id>`): from the loaded rows,
  // or read from the server when the list does not hold it (the list is the newest only).
  const [idField, setIdField] = useState('');
  const [openFailure, setOpenFailure] = useState<string | null>(null);
  // The number of the newest id asked for: the answer for an older one is dropped.
  const asked = useRef(0);
  const openById = useCallback((raw: string, listed: readonly IncidentView[]) => {
    const id = raw.trim();
    if (!id) return;
    const mine = ++asked.current;
    setOpenFailure(null);
    const row = listed.find((i) => i.id === id);
    if (row) {
      setTriage(row);
      return;
    }
    api.incidentGet(id)
      .then((r) => {
        if (mine !== asked.current) return;
        if (r.ok && r.incident) setTriage(r.incident);
        // The server answers an unknown id with HTTP 200 and ok:false: that is not an empty record.
        else setOpenFailure(`No incident was opened for the id ${id}: ${r.error || 'the server did not return it'}.`);
      })
      .catch((e: unknown) => {
        if (mine !== asked.current) return;
        const message = e instanceof Error ? e.message : String(e);
        setOpenFailure(
          isRefusal(e)
            ? `This token may not read incident ${id} (${message}).`
            : `Incident ${id} could not be read: ${message}.`,
        );
      });
  }, []);
  // `?incident=<id>` waits for the first read of the list, so a listed incident needs no second request.
  const [listRead, setListRead] = useState(false);
  useEffect(() => {
    if (!incidentParam || !listRead) return;
    openById(incidentParam, incidents);
    setIncidentParam('');
  }, [incidents, incidentParam, listRead, openById, setIncidentParam]);

  // Only the newest read may update state: an older answer must not clear the stale mark of a
  // newer failure, or bring back rows a newer refusal removed.
  const attempt = useRef(0);
  // What was read before an outage is not current; it is read again when the server is back.
  const { outdated, answered } = useOutage(serverReachable, () => load());
  const load = useCallback(() => {
    const mine = ++attempt.current;
    setLoading(true);
    api.incidentList()
      .then((r) => {
        if (mine !== attempt.current) return;
        // The server answers a failed store read with HTTP 200, ok:false and an empty
        // list: that is not "No incidents recorded", and not 0 open in the sidebar.
        if (r.ok === false) {
          setFailure(r.error || 'the server reported a failure listing incidents');
          onCountChange?.(undefined);
          return;
        }
        const list = r.incidents ?? [];
        answered();
        setFailure(null);
        setIncidents(list);
        // Older incidents past the server's cap are not returned: say so.
        const page = r as { total?: unknown; truncated?: unknown };
        setTotal(page.truncated === true && typeof page.total === 'number' ? page.total : null);
        setCovers(incidentWindow(list, page, Date.now()));
        setIncomplete(page.truncated !== false);
        onCountChange?.(openIncidentBadge(list, page.truncated));
      })
      .catch((e) => {
        if (mine !== attempt.current) return;
        onCountChange?.(undefined);
        const message = e instanceof Error ? e.message : String(e);
        // A refusal (403): what was shown before may no longer be read, so it goes.
        if (isRefusal(e)) {
          setIncidents([]);
          setTriage(null);
          setCovers(null);
          setTotal(null);
          setConfirming(null);
          setFailure(refusalText(message, 'incidents'));
        } else {
          setFailure(message);
        }
      })
      .finally(() => {
        if (mine !== attempt.current) return;
        setLoading(false);
        setListRead(true);
      });
  }, [onCountChange, answered]);
  useEffect(() => {
    load();
    // An answer that arrives after the tab is gone is dropped too.
    return () => { attempt.current++; };
  }, [load]);

  // A failed refresh keeps the rows it has, marked stale. With no row to keep it is an error,
  // never an empty list.
  const stale = failure !== null && incidents.length > 0;
  const error = incidents.length === 0 && !loading ? failure : null;
  const notCurrent = stale || outdated;

  // Live clock: re-render the countdowns every 30s.
  useEffect(() => {
    const t = setInterval(() => setNow(Date.now()), 30_000);
    return () => clearInterval(t);
  }, []);

  const { announce } = useToast();
  // The list is read again after a refusal too: the row must show what the server holds.
  const transition = useMutation(
    (id: string, to: string, from: string) => api.incidentTransition(id, to, from),
    { successMessage: 'Incident advanced', onSuccess: () => { announce(''); load(); }, onError: () => { announce(''); load(); } },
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
    if (!confirming || !preview) return;
    // The row's button shows only a spinner; the toast says how the change ended.
    announce(`${preview.confirmLabel}: in progress.`);
    refocusRow.current = confirming.incident.id;
    void transition.run(confirming.incident.id, confirming.to, confirming.incident.status);
    setConfirming(null);
  };
  const exportInc = useMutation(
    (id: string, fmt: 'aim' | 'nis2') => api.incidentExport(id, fmt),
    { silentSuccess: true },
  );
  useSpokenEnd(exportInc.pending, exportInc.result?.report && !exportInc.error
    ? `Incident export (${exportInc.result.format}): the report is shown.` : null);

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
    { key: 'status', header: 'Status', className: 'w-40', sortValue: (r) => r.status,
      render: (r) => (
        <span className="inline-flex items-center gap-1.5">
          <StateBadge state={notCurrent ? 'stale' : incidentState(r.status)} />
          <span className="text-[10px] uppercase font-mono text-[var(--color-text-muted)]">{r.status}</span>
        </span>
      ) },
    { key: 'deadline', header: 'Art.73 deadline', className: 'w-48', sortValue: (r) => r.nearest_deadline ?? '',
      render: (r) => {
        if (!r.nearest_deadline) return <span className="text-[10px] text-[var(--color-text-faint)]">—</span>;
        const obligation = r.nearest_obligation?.replace('art73_', 'Art.73 ');
        // The live urgency countdown only makes sense while reporting is still
        // pending (status=open). Once reported/closed the obligation is no
        // longer an action item — show a static "filed" marker, not a ticker.
        if (r.status !== 'open') {
          const filing = filingState(r);
          return (
            <span data-testid="incident-filing" className="text-[10px] font-mono text-[var(--color-text-faint)]">
              {filing === 'filed' ? '✓ filed' : filing === 'not-marked' ? 'not marked reported' : 'filing unknown'}
              <span className="ml-1">{obligation}</span>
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
  ], [now, notCurrent]);

  return (
    <TabShell
      title="Incidents"
      subtitle="EU AI Act Art. 73 serious-incident records with a live reporting-deadline clock."
      cli={['nova incident open', 'nova incident list', 'nova incident status', 'nova incident export']}
      help="The clock anchors to awareness (or occurrence). Deadlines: 15 days standard (Art.73(2)), 10 days for death (73(4)), 2 days for widespread/critical-infra (73(3)). Operational aid, not legal advice. Each row reads active (open or reported), closed, or unknown; closed does not say the problem was resolved. Rows kept after a failed refresh, or read before the server became unreachable, read stale, and a list the server did not return in full is marked partial. A status change (→ reported, → closed) is previewed and confirmed first, and cannot be undone. Triage (per row, experimental) opens a read-only panel: linked runs, a timeline, and copyable next commands; it runs nothing."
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

      {covers !== null && !error && (
        <div
          data-testid="incident-data-state"
          className="flex flex-wrap items-center gap-2 text-[11px] font-mono text-[var(--color-text-muted)]"
        >
          {notCurrent && <DataStateBadge state="stale" />}
          {incomplete && <DataStateBadge state="partial" />}
          <span>Active means open or reported. Closed does not say the problem was resolved.</span>
        </div>
      )}

      {!serverReachable && covers !== null && (
        <p role="status" aria-label="Server unreachable" className="text-xs text-[var(--color-status-failure)]">
          The server is unreachable. What is shown below was read before and is not current.
        </p>
      )}

      {stale && (
        <LoadError
          stale
          what="incidents"
          error={failure}
          note="The rows below are from an earlier read and are not current."
          onRetry={load}
        />
      )}

      {!error && !loading && total !== null && (
        <PartNotice testId="incidents-part" shown={`Showing the newest ${incidents.length} of ${total} incidents;`}>
          the open count covers only these.
        </PartNotice>
      )}

      <form
        className="flex flex-wrap items-end gap-2"
        onSubmit={(e) => {
          e.preventDefault();
          openById(idField, incidents);
        }}
      >
        <div>
          <label htmlFor="incident-id-field" className="block text-[11px] font-medium text-[var(--color-text-muted)] mb-1">
            Incident id
          </label>
          <input
            id="incident-id-field"
            value={idField}
            onChange={(e) => setIdField(e.target.value)}
            placeholder="inc-0123abcd4567"
            aria-describedby="incident-id-hint"
            className={`${FIELD_EDGE} w-64 max-w-full rounded bg-[var(--color-bg-raised)] px-2 py-1.5 text-xs font-mono text-[var(--color-text)] placeholder:text-[var(--color-text-faint)] focus:outline-none`}
          />
        </div>
        <Button type="submit" size="sm" disabled={idField.trim() === ''}>Open record</Button>
        <p id="incident-id-hint" className="basis-full text-[11px] text-[var(--color-text-faint)]">
          Opens the full record and every reporting deadline of one incident, also one that is not in the list below.
        </p>
      </form>

      {openFailure && (
        <p role="alert" data-testid="incident-open-failure" className="text-xs text-[var(--color-status-failure)] break-words">
          {openFailure}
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
        empty={
          <EmptyState
            message={notCurrent ? 'No incidents in the last read.' : 'No incidents recorded.'}
            cliCommand="nova incident open --title …"
          />
        }
        minWidth={960}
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
