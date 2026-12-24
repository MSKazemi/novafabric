import { useId, useMemo, useState } from 'react';
import { clsx } from 'clsx';

import type { AlignedRow } from './alignedComparison';
import ContentWordDiff from './ContentWordDiff';
import {
  CONTENT_ASPECTS,
  contentNotStored,
  findRecord,
  pairFieldRows,
  readableJson,
  type RecordLookup,
} from './pairFields';

/**
 * Field-level detail of one aligned pair (issue #270, third slice), shown
 * beneath the selected row of the aligned comparison.
 *
 * - The pair's metadata side by side, each differing field marked in words.
 * - Each side's record as stored, behind a button: indented JSON, long string
 *   values shortened (with the number of characters left out), the whole text
 *   capped, and a Copy action that copies the record unshortened.
 *
 * Nothing here is a verdict: the row's verdict and aspects are the server's.
 * The records come from the capsules the Diff tab loaded — the same records the
 * run explorer's Event inspector shows — and record content is rendered only
 * after the user opens a record or asks for the word differences.
 */

export interface StreamRecords {
  model_calls: readonly unknown[];
  tool_calls: readonly unknown[];
  /** Set when these are only the first records of the run: `totals` says how many it has. */
  page?: { totals: Record<string, number> };
}

function SideNote({ side, lookup }: { side: 'A' | 'B'; lookup: RecordLookup }) {
  if (lookup.kind === 'found') return null;
  return (
    <p className="text-[11px] text-[var(--color-text-muted)]">
      Run {side}: {lookup.kind === 'no_call' ? (side === 'A' ? 'no call (added in B).' : 'no call (removed in B).') : lookup.why}
    </p>
  );
}

function RecordJson({ side, record, pairName }: { side: 'A' | 'B'; record: Record<string, unknown>; pairName: string }) {
  const [open, setOpen] = useState(false);
  const [message, setMessage] = useState('');
  const regionId = useId();
  const shown = useMemo(() => (open ? readableJson(record) : null), [open, record]);
  const copy = async () => {
    try {
      // The record as stored: never the shortened display text.
      await navigator.clipboard.writeText(JSON.stringify(record, null, 2));
      setMessage(`Run ${side} record copied.`);
    } catch {
      setMessage('Clipboard unavailable. Open the record and select its text to copy it manually.');
    }
  };
  const button = 'rounded border border-[var(--color-border-strong)] px-2 py-0.5 text-[11px] font-medium text-[var(--color-text)] hover:bg-[var(--color-bg-raised)] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--color-accent)]';
  return (
    <div className="min-w-0 space-y-1">
      <div className="flex flex-wrap items-center gap-1.5">
        <button
          type="button"
          className={button}
          aria-expanded={open}
          aria-controls={open ? regionId : undefined}
          onClick={() => setOpen(o => !o)}
        >
          {open ? `Hide run ${side} record` : `Show run ${side} record as stored`}
        </button>
        <button type="button" className={button} onClick={() => void copy()}>
          {`Copy run ${side} record JSON`}
        </button>
      </div>
      <p role="status" aria-live="polite" className="text-[11px] text-[var(--color-text-muted)] min-h-[1em]">{message}</p>
      {shown && (
        <>
          <pre
            id={regionId}
            // A scrollable region must be reachable from the keyboard.
            tabIndex={0}
            role="region"
            aria-label={`Run ${side} record as stored, ${pairName}`}
            className="max-h-72 overflow-auto rounded border border-[var(--color-border)] bg-[var(--color-bg-sunken)] p-2 text-[10px] font-mono whitespace-pre-wrap break-all focus-visible:outline-2 focus-visible:outline-[var(--color-accent)]"
          >
            {shown.text}
          </pre>
          {(shown.shortenedStrings > 0 || shown.cut) && (
            <p className="text-[10px] text-[var(--color-text-faint)]">
              {shown.shortenedStrings > 0 && `${shown.shortenedStrings} long value${shown.shortenedStrings !== 1 ? 's' : ''} shortened for reading. `}
              {shown.cut && `Showing the first ${shown.text.length.toLocaleString('en-US')} of ${shown.fullLength.toLocaleString('en-US')} characters. `}
              Copy gives the record as stored, in full.
            </p>
          )}
        </>
      )}
    </div>
  );
}

export default function PairDetail({
  row, pairName, recordsA, recordsB, onClose,
}: {
  row: AlignedRow;
  /** "Model calls pair #3", for headings and region names. */
  pairName: string;
  /** Each run's records, or null when that run's capsule could not be loaded. */
  recordsA: StreamRecords | null;
  recordsB: StreamRecords | null;
  onClose: () => void;
}) {
  const headingId = useId();
  const lookupA = findRecord(recordsA?.[row.stream], row.stream, row.idA, row.verdict !== 'added', recordsA?.page?.totals[row.stream]);
  const lookupB = findRecord(recordsB?.[row.stream], row.stream, row.idB, row.verdict !== 'removed', recordsB?.page?.totals[row.stream]);
  const recA = lookupA.kind === 'found' ? lookupA.record : null;
  const recB = lookupB.kind === 'found' ? lookupB.record : null;
  const fields = useMemo(() => pairFieldRows(row.stream, recA, recB), [row.stream, recA, recB]);
  const differing = fields.filter(f => f.differs).length;
  const hiddenAspects = row.aspects.filter(a => CONTENT_ASPECTS[row.stream].includes(a));
  const notStored = ([['A', recA], ['B', recB]] as const).flatMap(([side, record]) => {
    const what = record ? contentNotStored(row.stream, record) : null;
    return what ? [{ side, what }] : [];
  });

  return (
    <section aria-labelledby={headingId} data-testid="pair-detail" className="space-y-2 rounded border border-[var(--color-border)] bg-[var(--color-bg)] p-3">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <h3 id={headingId} className="text-xs font-semibold text-[var(--color-text)]">Fields of {pairName}</h3>
        <button
          type="button"
          onClick={onClose}
          className="rounded px-2 py-0.5 text-[11px] text-[var(--color-text-muted)] hover:text-[var(--color-text)] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--color-accent)]"
        >
          Hide fields
        </button>
      </div>
      <p className="text-[11px] text-[var(--color-text-faint)]">
        Values as recorded in each run's capsule. The verdict is the server's; "differs" marks a shown value that is not the same in both runs. Message, choice, argument and result content is not listed in this table.
      </p>
      <SideNote side="A" lookup={lookupA} />
      <SideNote side="B" lookup={lookupB} />
      {notStored.map(({ side, what }) => (
        <p key={side} className="text-[11px] text-[var(--color-text-muted)]">Run {side} did not store {what}.</p>
      ))}

      {fields.length > 0 && (
        <div className="overflow-x-auto">
          <table className="w-full text-xs border-collapse">
            {/* Named without the stream title, so it never matches a lookup of the stream tables by name. */}
            <caption className="sr-only">Recorded fields, run A beside run B: {differing} of {fields.length} differ</caption>
            <thead>
              <tr className="text-left text-[10px] uppercase tracking-wide text-[var(--color-text-faint)]">
                <th scope="col" className="py-1 pr-2 font-medium">Field</th>
                <th scope="col" className="py-1 pr-2 font-medium">Run A</th>
                <th scope="col" className="py-1 pr-2 font-medium">Run B</th>
                <th scope="col" className="py-1 font-medium">Same?</th>
              </tr>
            </thead>
            <tbody>
              {fields.map(f => (
                <tr key={f.key} data-field={f.key} data-differs={f.differs ? 'true' : undefined} className="border-t border-[var(--color-border)] align-top">
                  <th scope="row" className="py-1 pr-2 text-left font-normal text-[var(--color-text-muted)]">{f.label}</th>
                  <td className={clsx('py-1 pr-2 font-mono break-all', f.differs && 'text-[var(--color-status-pending)]')}>
                    {f.a ?? <span className="text-[var(--color-text-faint)]">not recorded</span>}
                  </td>
                  <td className={clsx('py-1 pr-2 font-mono break-all', f.differs && 'text-[var(--color-status-pending)]')}>
                    {f.b ?? <span className="text-[var(--color-text-faint)]">not recorded</span>}
                  </td>
                  <td className="py-1 whitespace-nowrap">{f.differs ? <strong className="font-semibold">differs</strong> : 'same'}</td>
                </tr>
              ))}
            </tbody>
          </table>
          <p className="mt-1 text-[11px] text-[var(--color-text-muted)]">
            {differing} of {fields.length} field{fields.length !== 1 ? 's' : ''} differ.
          </p>
        </div>
      )}
      {row.notCompared !== null && (
        <p className="text-[11px] text-[var(--color-status-pending)]">
          The server could not compare this pair's content ({row.notCompared}), so it is not known whether the content is the same.
        </p>
      )}
      {row.aspects.includes('content') && (
        <p className="text-[11px] text-[var(--color-text-muted)]">
          The server found a content difference by comparing keyed digests; these records may not hold the content itself.
        </p>
      )}
      {row.verdict === 'changed' && hiddenAspects.length > 0 && (
        <p className="text-[11px] text-[var(--color-text-muted)]">
          The server reports a {hiddenAspects.join(' and ')} change. Part of it may be in content this table does not list; open the records below to {notStored.length > 0 ? 'see what each run stored' : 'read them in full'}.
        </p>
      )}

      {recA && recB && <ContentWordDiff key={row.key} stream={row.stream} a={recA} b={recB} />}

      {(recA || recB) && (
        <div className="grid gap-3 sm:grid-cols-2">
          {recA ? <RecordJson side="A" record={recA} pairName={pairName} /> : <div />}
          {recB ? <RecordJson side="B" record={recB} pairName={pairName} /> : <div />}
        </div>
      )}
    </section>
  );
}
