import { clsx } from 'clsx';
import { shortId } from '../../lib/shortId';
import { plainText } from '../../lib/traceUtils';
import EmptyState from '../ui/EmptyState';

interface RawSpan {
  span_id?: string;
  /** Capsule trace spans carry `parent_span_id`; `parent` is the older spelling. */
  parent_span_id?: string;
  parent?: string;
  name?: string;
  duration_ms?: number;
  kind?: string;
}

interface FlatSpan {
  path: string;   // e.g. "root/model_001"
  name: string;
  duration_ms: number;
  kind: string;
  depth: number;
}

export function flattenSpans(spans: RawSpan[]): FlatSpan[] {
  // Review frontend-dashboard-15: reading only `parent` made every capsule span a root,
  // so two structurally different traces rendered as identical. Every parentless span is
  // a root, and a visited set keeps a malformed trace (parent cycle, duplicate span id)
  // from recursing without end (-17). A span whose parent is not in the trace is a root
  // too: left out, it could differ between two runs without being seen.
  const ids = new Set(spans.map((s) => s.span_id).filter(Boolean));
  const childrenOf = new Map<string, RawSpan[]>();
  const roots: RawSpan[] = [];
  for (const s of spans) {
    const parent = s.parent_span_id || s.parent;
    if (!parent || !ids.has(parent)) roots.push(s);
    else {
      if (!childrenOf.has(parent)) childrenOf.set(parent, []);
      childrenOf.get(parent)!.push(s);
    }
  }

  const result: FlatSpan[] = [];
  const seen = new Set<RawSpan>();
  function walk(sp: RawSpan, parentPath: string, depth: number) {
    if (seen.has(sp)) return;
    seen.add(sp);
    const name = plainText(sp.name);
    const path = parentPath ? `${parentPath}/${name ?? '?'}` : (name ?? 'root');
    result.push({ path, name: name ?? '?', duration_ms: sp.duration_ms ?? 0, kind: sp.kind ?? 'internal', depth });
    for (const child of childrenOf.get(sp.span_id ?? '') ?? []) {
      walk(child, path, depth + 1);
    }
  }
  for (const root of roots) walk(root, '', 0);
  return result;
}

type DiffKind = 'same' | 'changed' | 'added' | 'removed';

interface SpanDiff {
  name: string;
  depth: number;
  kind: DiffKind;
  a?: FlatSpan;
  b?: FlatSpan;
  durationDelta?: number; // ms
  durationPct?: number;   // % change
}

/** The n-th span on a path is matched with the n-th on that path in the other run. */
function byOccurrence(spans: FlatSpan[]): Map<string, FlatSpan> {
  const count = new Map<string, number>();
  return new Map(spans.map((s) => {
    const n = count.get(s.path) ?? 0;
    count.set(s.path, n + 1);
    return [JSON.stringify([s.path, n]), s];
  }));
}

export function diffSpans(aSpans: FlatSpan[], bSpans: FlatSpan[]): SpanDiff[] {
  const aByKey = byOccurrence(aSpans);
  const bByKey = byOccurrence(bSpans);

  // Stable order: use A ordering first, then B additions
  const orderedKeys = [...aByKey.keys(), ...[...bByKey.keys()].filter((k) => !aByKey.has(k))];

  return orderedKeys.map(key => {
    const a = aByKey.get(key);
    const b = bByKey.get(key);
    const name = (a ?? b)!.name;
    const depth = (a ?? b)!.depth;

    if (a && b) {
      const delta = b.duration_ms - a.duration_ms;
      const pct = a.duration_ms > 0 ? (delta / a.duration_ms) * 100 : 0;
      const changed = Math.abs(delta) > 50 || Math.abs(pct) > 10;
      return { name, depth, kind: changed ? 'changed' : 'same', a, b, durationDelta: delta, durationPct: pct };
    }
    if (a && !b) return { name, depth, kind: 'removed', a };
    return { name, depth, kind: 'added', b };
  });
}

function fmtMs(ms: number) {
  return ms >= 1000 ? `${(ms / 1000).toFixed(2)}s` : `${ms}ms`;
}

function DiffBadge({ kind, delta, pct }: { kind: DiffKind; delta?: number; pct?: number }) {
  if (kind === 'added') return (
    <span className="text-[9px] uppercase tracking-wider px-1.5 py-px rounded bg-[color-mix(in_oklab,var(--color-status-success)_15%,transparent)] text-[var(--color-status-success)] font-medium">
      +added
    </span>
  );
  if (kind === 'removed') return (
    <span className="text-[9px] uppercase tracking-wider px-1.5 py-px rounded bg-[color-mix(in_oklab,var(--color-status-failure)_15%,transparent)] text-[var(--color-status-failure)] font-medium">
      −removed
    </span>
  );
  if (kind === 'changed' && delta != null) return (
    <span className={clsx(
      'text-[9px] font-mono tabular-nums px-1.5 py-px rounded font-medium',
      delta > 0
        ? 'bg-[color-mix(in_oklab,var(--color-status-failure)_12%,transparent)] text-[var(--color-status-failure)]'
        : 'bg-[color-mix(in_oklab,var(--color-status-success)_12%,transparent)] text-[var(--color-status-success)]',
    )}>
      {delta > 0 ? '+' : ''}{fmtMs(delta)} ({pct != null ? `${delta > 0 ? '+' : ''}${pct.toFixed(0)}%` : '?'})
    </span>
  );
  return null;
}

interface TraceDiffGraphProps {
  runAId: string;
  runBId: string;
  traceA: unknown[];
  traceB: unknown[];
  /** The run comparison found differences; this view compares less than it does. */
  runDiffers?: boolean;
  /** Lines of the two runs' `trace.jsonl` the server could not read. */
  unreadLines?: number;
}

export default function TraceDiffGraph({ runAId, runBId, traceA, traceB, runDiffers, unreadLines = 0 }: TraceDiffGraphProps) {
  const aSpans = flattenSpans(traceA as RawSpan[]);
  const bSpans = flattenSpans(traceB as RawSpan[]);
  const diffs = diffSpans(aSpans, bSpans);
  // Spans in a parent cycle are never reached from a root, so they are not compared.
  const unplaced = traceA.length - aSpans.length + (traceB.length - bSpans.length);

  const aRoot = aSpans[0];
  const bRoot = bSpans[0];
  const totalDelta = aRoot && bRoot ? bRoot.duration_ms - aRoot.duration_ms : null;

  const added   = diffs.filter(d => d.kind === 'added').length;
  const removed = diffs.filter(d => d.kind === 'removed').length;
  const changed = diffs.filter(d => d.kind === 'changed').length;

  const unreadNote = unreadLines > 0
    ? `${unreadLines} trace line${unreadLines === 1 ? '' : 's'} could not be read and ${unreadLines === 1 ? 'was' : 'were'} not compared`
    : null;

  if (diffs.length === 0 && unplaced === 0 && !unreadNote) {
    return <EmptyState variant="line" className="p-4" message="No trace data available for one or both runs." />;
  }

  return (
    <div>
      {/* Summary */}
      <div className="flex flex-wrap items-center gap-4 mb-4 text-xs">
        <div className="font-mono text-[var(--color-text-faint)]">
          <span className="text-[var(--color-text)]">{shortId(runAId, 12)}</span> → <span className="text-[var(--color-text)]">{shortId(runBId, 12)}</span>
        </div>
        {totalDelta != null && (
          <span className={clsx('font-mono tabular-nums font-medium', totalDelta > 0 ? 'text-[var(--color-status-failure)]' : 'text-[var(--color-status-success)]')}>
            total: {totalDelta > 0 ? '+' : ''}{fmtMs(totalDelta)}
          </span>
        )}
        {changed > 0 && <span className="text-[var(--color-status-pending)]">{changed} changed</span>}
        {added   > 0 && <span className="text-[var(--color-status-success)]">+{added} added</span>}
        {removed > 0 && <span className="text-[var(--color-status-failure)]">−{removed} removed</span>}
        {added === 0 && removed === 0 && changed === 0 && unplaced === 0 && !unreadNote && (
          <span className="text-[var(--color-text-faint)]">no span added, removed or retimed</span>
        )}
        {unplaced > 0 && (
          <span className="text-[var(--color-status-pending)]">
            {unplaced} span{unplaced === 1 ? '' : 's'} could not be placed in the tree and {unplaced === 1 ? 'was' : 'were'} not compared
          </span>
        )}
        {unreadNote && <span className="text-[var(--color-status-pending)]">{unreadNote}</span>}
      </div>

      {added === 0 && removed === 0 && changed === 0 && (
        <p className="mb-3 text-xs text-[var(--color-status-pending)]">
          Limited comparison: only span names, nesting and duration were compared, not what the spans contain
          (such as status, attributes, inputs or outputs).
        </p>
      )}

      {runDiffers && (
        <p className="mb-3 text-xs text-[var(--color-status-pending)]">
          The runs differ: see the comparison above. This view compares only span names, nesting and duration.
        </p>
      )}

      {/* Whatever it found, the view says what it read: the two notes above say it when
          they show, so this is for a result that found something and the runs agree. */}
      {(added > 0 || removed > 0 || changed > 0) && !runDiffers && (
        <p className="mb-3 text-xs text-[var(--color-text-faint)]">
          This view compares only span names, nesting and duration, not what the spans contain
          (such as status, attributes, inputs or outputs).
        </p>
      )}

      {/* Span-by-span comparison */}
      {/* A wide table scrolls sideways, so the scroll area takes keyboard focus. */}
      <div role="group" aria-label="Span durations, side by side" tabIndex={0} className="rounded border border-[var(--color-border)] overflow-x-auto focus-visible:outline-2 focus-visible:outline-[var(--color-accent)]">
      <div role="table" aria-label="Span durations" className="min-w-[640px]">
        {/* Header */}
        <div role="row" className="grid grid-cols-[220px_1fr_1fr_160px] text-[9px] uppercase tracking-wider text-[var(--color-text-faint)] font-medium border-b border-[var(--color-border)] bg-[var(--color-bg-sunken)]">
          <div role="columnheader" className="px-3 py-2">Span</div>
          <div role="columnheader" className="px-3 py-2 text-right border-l border-[var(--color-border)]">A · {shortId(runAId, 8)}</div>
          <div role="columnheader" className="px-3 py-2 text-right border-l border-[var(--color-border)]">B · {shortId(runBId, 8)}</div>
          <div role="columnheader" className="px-3 py-2 border-l border-[var(--color-border)]">Delta</div>
        </div>

        {diffs.map((d, i) => (
          <div
            key={d.name + i}
            role="row"
            className={clsx(
              'grid grid-cols-[220px_1fr_1fr_160px] items-center text-xs border-b border-[var(--color-border)] last:border-0 transition-colors',
              d.kind === 'added'   && 'bg-[color-mix(in_oklab,var(--color-status-success)_5%,transparent)]',
              d.kind === 'removed' && 'bg-[color-mix(in_oklab,var(--color-status-failure)_5%,transparent)]',
              d.kind === 'changed' && 'bg-[color-mix(in_oklab,var(--color-status-pending)_4%,transparent)]',
              d.kind === 'same'    && 'hover:bg-[var(--color-bg-sunken)]',
            )}
          >
            {/* Name */}
            <div role="rowheader" className="px-2 py-2 font-mono truncate" style={{ paddingLeft: `${d.depth * 12 + 8}px` }}>
              <span className={clsx(d.depth === 0 ? 'text-[var(--color-text)] font-medium' : 'text-[var(--color-text-muted)]')}>
                {d.name}
              </span>
            </div>

            {/* A duration */}
            <div role="cell" className="px-3 py-2 text-right border-l border-[var(--color-border)] font-mono tabular-nums">
              {d.a ? (
                <span className={clsx(d.kind === 'removed' ? 'text-[var(--color-status-failure)] line-through' : 'text-[var(--color-text-muted)]')}>
                  {fmtMs(d.a.duration_ms)}
                </span>
              ) : <span className="text-[var(--color-text-faint)]">—</span>}
            </div>

            {/* B duration */}
            <div role="cell" className="px-3 py-2 text-right border-l border-[var(--color-border)] font-mono tabular-nums">
              {d.b ? (
                <span className={clsx(d.kind === 'added' ? 'text-[var(--color-status-success)]' : 'text-[var(--color-text-muted)]')}>
                  {fmtMs(d.b.duration_ms)}
                </span>
              ) : <span className="text-[var(--color-text-faint)]">—</span>}
            </div>

            {/* Delta */}
            <div role="cell" className="px-3 py-2 border-l border-[var(--color-border)]">
              <DiffBadge kind={d.kind} delta={d.durationDelta} pct={d.durationPct} />
            </div>
          </div>
        ))}
      </div>
      </div>

      <p className="mt-3 text-[10px] text-[var(--color-text-faint)] font-mono">
        Spans matched by tree path, repeated names in order. Duration delta &gt; 50ms or &gt; 10% flagged as changed.
      </p>
    </div>
  );
}
