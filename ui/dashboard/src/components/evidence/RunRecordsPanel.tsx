// What one run stored about itself, one section per kind of record, read once from the run
// record. Experimental. Stored results only: nothing is computed or compared again.
import { useRef, useState } from 'react';
import { api } from '../../lib/api';
import { FIELD_EDGE } from '../../lib/fieldClass';
import { readFrontierSafety, type FrontierSafetyView } from '../../lib/frontierSafety';
import { readMediaProvenance, type MediaProvenanceView } from '../../lib/mediaProvenance';
import ActionButton from '../ui/ActionButton';
import LoadError from '../ui/LoadError';
import SegmentedControl from '../ui/primitives/SegmentedControl';
import FrontierSafetySection, { frontierSafetyCount, safetyCommand } from './FrontierSafetySection';
import MediaProvenanceSection, { mediaProvenanceCount, provenanceCommand } from './ProvenanceRecordPanel';

type Kind = 'media' | 'safety';

interface Read {
  runId: string;
  path: string | null;
  media: MediaProvenanceView;
  safety: FrontierSafetyView;
  findings: string[];
  /** A new read starts its section again, filters included. */
  serial: number;
}

// The leading space keeps the kind and its count two words to a screen reader.
const meta = (n: number | 'unreadable') => ` ${n === 0 ? 'none' : typeof n === 'number' ? n.toLocaleString('en-US') : n}`;

export default function RunRecordsPanel() {
  const [runId, setRunId] = useState('');
  const [kind, setKind] = useState<Kind>('media');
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
        path: detail.capsule_path || null,
        media: readMediaProvenance(detail),
        safety: readFrontierSafety(detail),
        findings: (detail.findings ?? []).map((f) => f.message),
        serial: mine,
      });
    } catch (e) {
      if (mine === ticket.current) setError(e);
    } finally {
      if (mine === ticket.current) setPending(false);
    }
  };

  return (
    <section aria-labelledby="run-records-title" className="rounded border border-[var(--color-border)] p-4 space-y-3">
      <div>
        <h2 id="run-records-title" className="text-sm font-medium text-[var(--color-text)]">
          Records of a run (experimental)
        </h2>
        <p className="text-xs text-[var(--color-text-muted)] mt-0.5">
          What a run stored about itself, one kind at a time. These are stored results: this page
          computes and compares nothing again.
        </p>
      </div>
      <form
        className="flex flex-wrap items-end gap-2"
        onSubmit={(e) => { e.preventDefault(); if (runId.trim()) void load(); }}
      >
        <label className="flex flex-col gap-1 text-[10px] text-[var(--color-text-faint)]">
          ID of the run
          <input
            name="run-records-id"
            value={runId}
            onChange={(e) => { setRunId(e.target.value); clear(); }}
            autoComplete="off"
            className={`${FIELD_EDGE} w-64 max-w-full px-2 py-1 text-xs font-mono rounded bg-[var(--color-bg)] text-[var(--color-text)]`}
          />
        </label>
        <ActionButton onClick={load} pending={pending} disabled={!runId.trim()} variant="primary">
          Read record
        </ActionButton>
      </form>
      {error !== null && (
        <LoadError
          what="the run record"
          error={error}
          cli={kind === 'media' ? provenanceCommand('show', null) : safetyCommand('control show', null)}
        />
      )}
      {read && (
        <>
          {read.findings.map((m) => (
            <p key={m} role="alert" className="text-xs text-[var(--color-status-failure)]">{m}</p>
          ))}
          {read.media.kind === 'unavailable' ? (
            <p role="alert" className="text-xs text-[var(--color-status-failure)]">
              The record cannot be read: the capsule of this run is not on disk.
            </p>
          ) : (
            <>
              <SegmentedControl<Kind>
                radio
                aria-label="Kind of record"
                value={kind}
                onChange={setKind}
                segments={[
                  { value: 'media', label: 'Media provenance', meta: meta(mediaProvenanceCount(read.media)) },
                  { value: 'safety', label: 'Frontier safety', meta: meta(frontierSafetyCount(read.safety)) },
                ]}
              />
              {kind === 'media' ? (
                <MediaProvenanceSection key={read.serial} view={read.media} runId={read.runId} path={read.path} />
              ) : (
                <FrontierSafetySection key={read.serial} view={read.safety} runId={read.runId} path={read.path} />
              )}
            </>
          )}
        </>
      )}
    </section>
  );
}
