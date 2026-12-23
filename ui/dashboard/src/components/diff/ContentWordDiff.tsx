import { useId, useMemo, useState } from 'react';

import type { StreamKey } from './alignedComparison';
import { MAX_PARTS, MAX_PART_CHARS, compareContent } from './contentDiff';
import { truncateText } from './pairFields';
import { MAX_CELLS, type WordSegment } from '../../lib/wordDiff';

/** Characters of an unchanged stretch kept each side of what was left out. */
const CONTEXT = 80;
/** Longest changed stretch drawn. */
const MAX_CHANGED = 2_000;

const BUTTON = 'rounded border border-[var(--color-border-strong)] px-2 py-0.5 text-[11px] font-medium text-[var(--color-text)] hover:bg-[var(--color-bg-raised)] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--color-accent)]';

function unchanged(text: string): string {
  if (text.length <= CONTEXT * 3) return text;
  return `${text.slice(0, CONTEXT)}\n… ${(text.length - CONTEXT * 2).toLocaleString('en-US')} characters the same …\n${text.slice(-CONTEXT)}`;
}

/** One run's side: its own words, with what the other run does not have marked. */
function Side({ side, label, segments }: { side: 'A' | 'B'; label: string; segments: WordSegment[] }) {
  const mine = side === 'A' ? 'removed' : 'added';
  // The mark is a line through or under the words as well as a tint, and is named for screen readers.
  const Mark = side === 'A' ? 'del' : 'ins';
  return (
    <div
      role="group"
      aria-label={`${label}, run ${side}`}
      tabIndex={0}
      className="min-w-0 max-h-60 overflow-auto rounded border border-[var(--color-border)] bg-[var(--color-bg-sunken)] p-2 font-mono text-[11px] whitespace-pre-wrap break-words text-[var(--color-text)] focus-visible:outline-2 focus-visible:outline-[var(--color-accent)]"
    >
      <span className="block text-[10px] font-semibold text-[var(--color-text-muted)]" aria-hidden="true">Run {side}</span>
      {segments.map((s, i) => {
        if (s.type === 'same') return <span key={i}>{unchanged(s.text)}</span>;
        if (s.type !== mine) return null;
        return (
          <Mark key={i} className={`rounded-sm text-[var(--color-text)] ${side === 'A' ? 'bg-[color-mix(in_oklab,var(--color-status-failure)_18%,transparent)] line-through' : 'bg-[color-mix(in_oklab,var(--color-status-success)_18%,transparent)] underline'}`}>
            <span className="sr-only">{side === 'A' ? ' only in A: ' : ' only in B: '}</span>
            {truncateText(s.text, MAX_CHANGED)}
          </Mark>
        );
      })}
    </div>
  );
}

function Parts({ stream, a, b }: { stream: StreamKey; a: Record<string, unknown>; b: Record<string, unknown> }) {
  const c = useMemo(() => compareContent(stream, a, b), [stream, a, b]);
  if (c.blocked) {
    return <>{c.blocked.map(line => <p key={line} className="text-[11px] text-[var(--color-text-muted)]">{line}</p>)}</>;
  }
  const differs = c.parts.some(p => p.kind === 'diff');
  return (
    <>
      {c.parts.map(part => (part.kind === 'note' ? (
        <p key={part.label} className="text-[11px] text-[var(--color-text-muted)]">{part.label}: {part.text}</p>
      ) : (
        <div key={part.label} className="space-y-1">
          <p className="text-[11px] font-medium text-[var(--color-text)]">{part.label}</p>
          <div className="grid gap-2 sm:grid-cols-2">
            <Side side="A" label={part.label} segments={part.segments} />
            <Side side="B" label={part.label} segments={part.segments} />
          </div>
        </div>
      )))}
      <p className="text-[11px] text-[var(--color-text-muted)]">
        {c.parts.length === 0 && (c.same > 0 ? 'No difference in the stored text compared here. ' : 'Neither record holds text to compare. ')}
        {c.same > 0 && `${c.same} part${c.same !== 1 ? 's have' : ' has'} the same stored text. `}
        {c.notShown > 0 && `${c.notShown} more differing part${c.notShown !== 1 ? 's are' : ' is'} not listed. `}
        {!differs && 'A change the server reports may be in something not compared here.'}
      </p>
      <p className="text-[10px] text-[var(--color-text-faint)]">
        Messages and choices are paired by position. Limits: {MAX_PART_CHARS.toLocaleString('en-US')} characters per text, {MAX_CELLS.toLocaleString('en-US')} comparisons per pair (about 1,000 differing words on each side), {MAX_PARTS} differing parts.
      </p>
    </>
  );
}

/**
 * Word differences of a pair's stored text. Content is computed and drawn only
 * after the reader asks, like the records below it.
 */
export default function ContentWordDiff({ stream, a, b }: { stream: StreamKey; a: Record<string, unknown>; b: Record<string, unknown> }) {
  const [open, setOpen] = useState(false);
  const id = useId();
  return (
    <div className="space-y-2">
      <button type="button" className={BUTTON} aria-expanded={open} aria-controls={open ? id : undefined} onClick={() => setOpen(o => !o)}>
        {open ? 'Hide word differences' : 'Show word differences'}
      </button>
      {open && <div id={id} data-testid="word-diff" className="space-y-2"><Parts stream={stream} a={a} b={b} /></div>}
    </div>
  );
}
