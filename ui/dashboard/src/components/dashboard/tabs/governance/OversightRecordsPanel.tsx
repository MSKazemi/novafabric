// Human-oversight records of one run (nova hitl thread show / override list /
// rationale show), read from the run record. Experimental, ADR-0150.
import { useRef, useState, type ReactNode } from 'react';
import { api } from '../../../../lib/api';
import { FIELD_EDGE } from '../../../../lib/fieldClass';
import { ROW_LIMIT, readOversightRecords, type OversightView } from '../../../../lib/oversightRecords';
import { shownRef, shownText } from '../../../../lib/shownText';
import ActionButton from '../../../ui/ActionButton';
import EmptyState from '../../../ui/EmptyState';
import LoadError from '../../../ui/LoadError';
import PartNotice from '../../../ui/PartNotice';
import { useSpokenEnd } from '@/components/ui/useStartAnnouncement';

const short = (digest: string) => (digest.length > 19 ? `${digest.slice(0, 19)}…` : digest);

const flag = (text: string) => (
  <span className="ml-1.5 text-[var(--color-status-failure)]">{text}</span>
);

interface Read {
  runId: string;
  view: OversightView;
  findings: string[];
}

function Records({ title, columns, rows, total, defects }: {
  title: string;
  columns: string[];
  rows: ReactNode[][];
  total: number;
  defects: string[];
}) {
  return (
    <div className="space-y-1">
      <h4 className="text-[10px] font-mono uppercase tracking-wider text-[var(--color-text-faint)]">
        {title} ({total})
      </h4>
      {rows.length === 0 ? (
        <p className="text-xs text-[var(--color-text-faint)]">None recorded.</p>
      ) : (
        <div className="overflow-x-auto">
          <table aria-label={title} className="w-full text-[10px] font-mono text-left">
            <thead className="text-[var(--color-text-faint)]">
              <tr>{columns.map((c) => <th key={c} className="py-1 pr-3 font-medium">{c}</th>)}</tr>
            </thead>
            <tbody>
              {rows.map((cells, i) => (
                <tr key={i} className="border-t border-[var(--color-border)] align-top">
                  {cells.map((cell, j) => <td key={j} className="py-1 pr-3 break-all">{cell}</td>)}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {total > rows.length && (
        <PartNotice testId="oversight-part" shown={`Showing the first ${ROW_LIMIT} of ${total}.`}>The CLI lists all of them.</PartNotice>
      )}
      {defects.map((d) => (
        <p key={d} className="text-[10px] font-mono text-[var(--color-status-failure)]">{d}</p>
      ))}
    </div>
  );
}

function View({ view }: { view: OversightView }) {
  if (view.kind === 'unavailable') {
    return (
      <p role="alert" className="text-xs text-[var(--color-status-failure)]">
        The records cannot be read: the capsule is not on disk.
      </p>
    );
  }
  if (view.kind === 'malformed') {
    return (
      <p role="alert" className="text-xs text-[var(--color-status-failure)]">
        The conversation facet is malformed, so nothing from it is shown.
      </p>
    );
  }
  if (view.kind === 'absent') return <EmptyState message="No conversation facet in this run." />;
  return (
    <div className="space-y-3">
      {view.duplicateTurnIds.length > 0 && (
        <p className="text-[10px] font-mono text-[var(--color-status-failure)]">
          Duplicate turn_id: {view.duplicateTurnIds.map(shownRef).join(', ')}
        </p>
      )}
      <Records
        title="Conversation thread"
        columns={['Turn', 'Parent', 'Role', 'Author', 'At', 'Content digest']}
        rows={view.turns.map((t) => [
          <>{shownRef(t.turnId)}{t.brokenParent && flag('broken parent')}</>,
          t.parent === null ? '—' : shownRef(t.parent), t.role, shownRef(t.author), t.at,
          <span title={t.digest}>{short(t.digest)}</span>,
        ])}
        total={view.turnTotal}
        defects={[]}
      />
      <Records
        title="Overrides"
        columns={['Turn', 'Overrider', 'Reason', 'At', 'Action replaced', 'By']}
        rows={view.overrides.records.map((r) => [
          <>{shownRef(r.turnRef)}{r.dangling && flag('dangling turn_ref')}</>,
          shownRef(r.overrider), r.reason, r.at,
          <span title={r.overridden}>{short(r.overridden)}</span>,
          <span title={r.replacement}>{short(r.replacement)}</span>,
        ])}
        total={view.overrides.total}
        defects={view.overrides.defects}
      />
      <Records
        title="Rationale"
        columns={['Turn', 'Model', 'Surfaced at', 'Stated-reason digest']}
        rows={view.rationales.records.map((r) => [
          <>{shownRef(r.turnRef)}{r.dangling && flag('dangling turn_ref')}</>,
          shownText(r.modelRef), r.surfacedAt,
          <span title={r.digest}>{short(r.digest)}</span>,
        ])}
        total={view.rationales.total}
        defects={view.rationales.defects}
      />
    </div>
  );
}

export default function OversightRecordsPanel({ runIds }: { runIds: string[] }) {
  const [runId, setRunId] = useState('');
  const [read, setRead] = useState<Read | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [pending, setPending] = useState(false);
  // Only the answer to the newest request is shown.
  const ticket = useRef(0);

  const clear = () => {
    ticket.current += 1;
    setRead(null);
    setError(null);
    setPending(false);
  };

  useSpokenEnd(pending, read ? 'Oversight records: read.' : null);

  const load = async () => {
    clear();
    const mine = ticket.current;
    const id = runId.trim();
    setPending(true);
    try {
      const detail = await api.getRunManifest(id);
      if (mine !== ticket.current) return;
      setRead({
        runId: id,
        view: readOversightRecords(detail),
        findings: (detail.findings ?? []).map((f) => f.message),
      });
    } catch (e) {
      if (mine === ticket.current) setError(e);
    } finally {
      if (mine === ticket.current) setPending(false);
    }
  };

  return (
    <section className="rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-raised)] p-4 space-y-3">
      <div>
        <h3 className="text-xs font-semibold text-[var(--color-text)]">Human-oversight records</h3>
        <p className="text-[10px] text-[var(--color-text-faint)] mt-0.5">
          Experimental. The conversation thread, overrides and surfaced rationale a run recorded.
          Record-only: nothing here judges whether oversight was adequate. Signatures, context
          receipts and delegation hops are not checked here; use <code className="font-mono">nova hitl</code>.
        </p>
      </div>
      <div className="flex flex-wrap items-end gap-2">
        <label className="flex flex-col gap-1 text-[10px] text-[var(--color-text-faint)]">
          Run ID
          <input
            value={runId}
            onChange={(e) => { setRunId(e.target.value); clear(); }}
            list="oversight-run-ids"
            placeholder="01JABC…"
            className={`${FIELD_EDGE} w-64 px-2 py-1 text-xs font-mono rounded bg-[var(--color-bg)] text-[var(--color-text)]`}
          />
        </label>
        <datalist id="oversight-run-ids">
          {runIds.map((id) => <option key={id} value={id} />)}
        </datalist>
        <ActionButton onClick={load} pending={pending} disabled={!runId.trim()} variant="primary">
          Read records
        </ActionButton>
      </div>
      {error !== null && (
        <LoadError what="the run record" error={error} cli="nova hitl thread show --capsule RUN_ID" />
      )}
      {read && (
        <>
          {read.findings.map((m) => (
            <p key={m} role="alert" className="text-xs text-[var(--color-status-failure)]">{m}</p>
          ))}
          <View view={read.view} />
        </>
      )}
    </section>
  );
}
