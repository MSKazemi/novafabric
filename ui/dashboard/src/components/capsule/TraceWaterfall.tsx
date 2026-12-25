import { useCallback, useEffect, useRef, useState, useMemo } from 'react';
import { clsx } from 'clsx';
import {
  type RawSpan,
  spanStatusOk,
  buildSpanAgentMap,
  agentTextColor,
  buildAgentColors,
  agentInitial,
  parseTs,
  normalizeModelCall,
  normalizeToolCall,
  propagateAgents,
  minOf,
} from '../../lib/traceUtils';
import { QUIET_TEXT_ON_TINT } from '../../lib/quietText';
import { WINDOW_ABOVE, uniqueKeys } from './rowFind';
import { loadedCount, type TracePart } from './tracePart';
import StatusMark from '../ui/primitives/StatusMark';
import WindowedRows from './WindowedRows';
import { callOutcome, durationText, recordedDuration } from './callFacts';

/** The event a drawn model/tool call row stands for (#268 synchronized selection). */
export interface TraceRowEvent {
  /** The shared `?event=` key. */
  key: string;
  /** Outcome as the Events view derives it, so both views agree on unknown. */
  outcome: 'ok' | 'failed' | 'unknown';
  /** Spoken label, e.g. "tool call read_file". */
  label: string;
}

/**
 * Optional selection shared with another view. Without it the waterfall is
 * read-only, as before.
 */
export interface TraceSync {
  /** Record object (an element of `modelCalls` / `toolCalls`) → its event. */
  rows: ReadonlyMap<object, TraceRowEvent>;
  /** Selected event key; '' = none. */
  selectedKey: string;
  /** The selected event's recorded `parent_span_id`: that span is marked. */
  selectedParentSpanId: string | null;
  /** Why a selected key has no row here; shown and announced instead of a highlight. */
  notDrawn: string | null;
  onSelect: (key: string) => void;
  /** Open the selected event's detail (the Events view). */
  onOpenDetail?: (key: string) => void;
  /** Opened from the Events view: focus the selected row's button once (never on a plain URL load). */
  focusSelected?: boolean;
  onFocused?: () => void;
  /**
   * Thread and Swimlane tabs: why they cannot show the selection (they draw
   * calls without a root span, so only some of `notDrawn`'s reasons apply).
   * Omitted = `notDrawn`.
   */
  notDrawnInCalls?: string | null;
  /** The run's first observed failure, for "Jump to first failure"; omitted = no control. */
  firstFailure?: FirstFailureTarget;
}

/** Where "Jump to first failure" goes, or why there is nowhere to go (#268, third slice). */
export type FirstFailureTarget =
  | { kind: 'found'; key: string; label: string }
  | { kind: 'none'; message: string };

/** A ruler tick. A long trace is counted in seconds: in ms the labels ran into each other. */
export function rulerLabel(ms: number, totalMs: number): string {
  if (totalMs < 10_000) return `${Math.round(ms)}ms`;
  const s = ms / 1000;
  return totalMs < 100_000 ? `${Number(s.toFixed(1))}s` : `${Math.round(s)}s`;
}

/** DOM id of a call row for an event key (used to scroll it into view). */
export function traceRowId(key: string): string {
  return `trace-row-${key.replace(/[^A-Za-z0-9_-]/g, '_')}`;
}

interface SpanNode {
  id: string;
  name: string;
  durationMs: number;
  kind: string;
  startOffset: number;   // ms from root start
  /** The duration as shown: a missing or withheld one is not 0. */
  durationText: string;
  timed: boolean;
  status: RawSpan['status'];
  /** Model/tool call rows only. */
  outcome?: TraceRowEvent['outcome'];
  agent?: string;
  children: SpanNode[];
  depth: number;
  /** Model/tool call rows only: the event it stands for, when a sync map was given. */
  event?: TraceRowEvent;
  /** Model/tool call rows only: no usable recorded `started_at` (no bar is drawn). */
  untimed?: boolean;
}

function durationOf(record: Record<string, unknown>): Pick<SpanNode, 'durationText' | 'timed'> {
  return { durationText: durationText(record), timed: recordedDuration(record) !== null };
}

function buildTree(
  spans: RawSpan[],
  modelCalls: Record<string, unknown>[],
  toolCalls: Record<string, unknown>[],
  rowEvents?: ReadonlyMap<object, TraceRowEvent>,
): { root: SpanNode | null; totalMs: number; agentColors: Map<string, string>; untimed: number; undrawn: number } {
  if (spans.length === 0) return { root: null, totalMs: 0, agentColors: new Map(), untimed: 0, undrawn: 0 };

  // Build agent map from spans (uses nova.agent.id attribute or nearest ancestor name)
  const spanAgentMap = buildSpanAgentMap(spans);

  // Normalise model/tool calls for timestamp lookup
  const normModels = modelCalls.map(normalizeModelCall);
  const normTools = toolCalls.map(normalizeToolCall);
  propagateAgents(normModels, normTools);

  // Collect all agent names for palette assignment
  const allAgents = [
    ...normModels.map(m => m.agent).filter(Boolean),
    ...normTools.map(t => t.agent).filter(Boolean),
    ...[...spanAgentMap.values()],
  ] as string[];
  const agentColors = buildAgentColors(allAgents);

  // Build tsMap: span_id → ms-from-root using parent_span_id matching
  const allTs = [
    ...normModels.map(m => m.startedMs),
    ...normTools.map(t => t.startedMs),
  ].filter(t => t > 0);
  const t0 = minOf(allTs);

  // Map from span_id to ms offset, using parent_span_id from calls
  const tsMap = new Map<string, number>();

  // Root always starts at 0
  const rootSpan = spans.find(s => !s.parent_span_id);
  if (rootSpan?.span_id) tsMap.set(rootSpan.span_id, 0);

  // Model calls: set their parent span's offset from model call's started_at
  for (const mc of normModels) {
    if (mc.parentSpanId && mc.startedMs > 0) {
      const off = Math.max(0, mc.startedMs - t0);
      if (!tsMap.has(mc.parentSpanId)) tsMap.set(mc.parentSpanId, off);
    }
  }
  // Tool calls same
  for (const tc of normTools) {
    if (tc.parentSpanId && tc.startedMs > 0) {
      const off = Math.max(0, tc.startedMs - t0);
      if (!tsMap.has(tc.parentSpanId)) tsMap.set(tc.parentSpanId, off);
    }
  }

  // For any span with started_at, use it directly
  for (const sp of spans) {
    if (sp.span_id && sp.started_at && t0 > 0) {
      const ts = parseTs(sp.started_at);
      if (ts > 0 && !tsMap.has(sp.span_id)) {
        tsMap.set(sp.span_id, Math.max(0, ts - t0));
      }
    }
  }

  // Build parent→children map + node map
  const childrenMap = new Map<string, SpanNode[]>();
  const nodeMap = new Map<string, SpanNode>();
  let root: SpanNode | null = null;

  const sorted = [...spans].sort((a, b) => {
    if (!a.parent_span_id) return -1;
    if (!b.parent_span_id) return 1;
    return (tsMap.get(a.span_id ?? '') ?? 0) - (tsMap.get(b.span_id ?? '') ?? 0);
  });

  for (const sp of sorted) {
    const id = sp.span_id ?? String(Math.random());
    const node: SpanNode = {
      id,
      name: sp.name ?? 'span',
      durationMs: sp.duration_ms ?? 0,
      ...durationOf(sp as Record<string, unknown>),
      kind: sp.kind ?? 'internal',
      startOffset: tsMap.get(id) ?? 0,
      status: sp.status,
      agent: spanAgentMap.get(id),
      children: [],
      depth: 0,
    };
    nodeMap.set(id, node);
    if (!sp.parent_span_id) {
      root = node;
    } else {
      if (!childrenMap.has(sp.parent_span_id)) childrenMap.set(sp.parent_span_id, []);
      childrenMap.get(sp.parent_span_id)!.push(node);
    }
  }

  function attach(node: SpanNode, depth: number) {
    node.depth = depth;
    node.children = childrenMap.get(node.id) ?? [];
    node.children.sort((a, b) => a.startOffset - b.startOffset);
    for (const c of node.children) attach(c, depth + 1);
  }
  if (root) attach(root, 0);

  // Fill missing offsets for orphaned children using sequential cursor
  function fillOffsets(node: SpanNode) {
    let cursor = node.startOffset;
    for (const c of node.children) {
      // Only fill if the offset is genuinely unknown (0 and cursor > 0)
      if (c.startOffset === 0 && cursor > 0) c.startOffset = cursor;
      cursor = Math.max(cursor, c.startOffset + c.durationMs);
      fillOffsets(c);
    }
  }
  if (root) fillOffsets(root);
  // A span whose parent is not recorded, or under another root, is in no row.
  const undrawn = Math.max(0, spans.length - visibleRows(root, NONE_COLLAPSED).length);

  // Attach synthetic child nodes for model calls and tool calls.
  // All model/tool calls are direct children of the root capture span.
  if (root) {
    const syntheticChildren: SpanNode[] = [];

    normModels.forEach((mc, i) => {
      const event = rowEvents?.get(modelCalls[i]);
      syntheticChildren.push({
        id: event?.key ?? (mc.id || `model-#${i}`),
        name: mc.model || 'model-call',
        durationMs: mc.durationMs,
        ...durationOf(mc.raw),
        outcome: callOutcome(mc.raw),
        kind: 'model',
        startOffset: mc.startedMs > 0 ? Math.max(0, mc.startedMs - t0) : 0,
        status: mc.status === 'success' || mc.status === 'ok' ? 'ok' : 'error',
        agent: mc.agent,
        children: [],
        depth: 1,
        event,
        untimed: mc.startedMs <= 0,
      });
    });

    normTools.forEach((tc, i) => {
      const event = rowEvents?.get(toolCalls[i]);
      syntheticChildren.push({
        id: event?.key ?? (tc.id || `tool-#${i}`),
        name: tc.toolName,
        durationMs: tc.durationMs,
        ...durationOf(tc.raw),
        outcome: callOutcome(tc.raw),
        kind: 'tool',
        startOffset: tc.startedMs > 0 ? Math.max(0, tc.startedMs - t0) : 0,
        status: tc.status === 'success' || tc.status === 'ok' ? 'ok' : 'error',
        agent: tc.agent,
        children: [],
        depth: 1,
        event,
        untimed: tc.startedMs <= 0,
      });
    });

    // Timed calls are merged with the span-tree children by start offset.
    // Calls with no recorded start time go last, in file order: placing them
    // at offset 0 would claim they ran first.
    const timed = syntheticChildren.filter(c => !c.untimed);
    const untimedCalls = syntheticChildren.filter(c => c.untimed);
    root.children = [
      ...[...root.children, ...timed].sort((a, b) => a.startOffset - b.startOffset),
      ...untimedCalls,
    ];
    return { root, totalMs: root.durationMs, agentColors, untimed: untimedCalls.length, undrawn };
  }

  return { root, totalMs: 0, agentColors, untimed: 0, undrawn };
}

/** The tree's rows from top to bottom, without what is inside a collapsed span. */
function visibleRows(root: SpanNode | null, collapsed: ReadonlySet<string>): SpanNode[] {
  const rows: SpanNode[] = [];
  const stack = root ? [root] : [];
  while (stack.length > 0) {
    const node = stack.pop()!;
    rows.push(node);
    if (collapsed.has(node.id)) continue;
    for (let i = node.children.length - 1; i >= 0; i--) stack.push(node.children[i]);
  }
  return rows;
}

const NONE_COLLAPSED: ReadonlySet<string> = new Set();

/** Height of a row in the windowed list: the 28px bar row and its divider. */
const ROW_PX = 29;

function SpanRow({
  node,
  rootDuration,
  isCollapsed,
  onToggle,
  agentColors,
  sync,
  tabIndex,
}: {
  node: SpanNode;
  rootDuration: number;
  isCollapsed: boolean;
  onToggle: (id: string) => void;
  agentColors: Map<string, string>;
  sync?: TraceSync;
  /** Windowed list only: 0 in its current row, -1 in the others. */
  tabIndex?: 0 | -1;
}) {
  const leftPct = rootDuration > 0 ? (node.startOffset / rootDuration) * 100 : 0;
  const widthPct = rootDuration > 0 ? Math.max((node.durationMs / rootDuration) * 100, 0.5) : 2;
  const hasChildren = node.children.length > 0;
  // A call row with an event takes the Events view's outcome: a call with no
  // recorded status is unknown, not an error.
  const outcome = node.event?.outcome ?? node.outcome ?? (spanStatusOk(node.status) ? 'ok' : 'failed');
  const ok = outcome !== 'failed';
  const unknown = outcome === 'unknown';
  const selectable = !!(sync && node.event);
  const isSelected = selectable && sync!.selectedKey === node.event!.key;
  const isSelectedParent = !node.event && !!sync?.selectedParentSpanId && sync.selectedParentSpanId === node.id;

  // Bar colour: model calls are violet; tool calls are teal; spans use outcome colour
  const barColor = unknown
    ? 'bg-[var(--color-text-faint)]'
    : node.kind === 'model'
    ? (ok ? 'bg-[var(--color-edge-attested-by)]' : 'bg-[var(--color-status-failure)]')
    : node.kind === 'tool'
    ? (ok ? 'bg-[var(--color-edge-contains)]' : 'bg-[var(--color-status-failure)]')
    : (ok ? 'bg-[var(--color-status-success)]' : 'bg-[var(--color-status-failure)]');

  // Name prefix icon for synthetic rows
  const kindPrefix = node.kind === 'model' ? '◈ ' : node.kind === 'tool' ? '⚙ ' : '';

  // Agent accent for the label column dot
  const agentColor = node.agent ? (agentColors.get(node.agent) ?? '#6b7280') : '#6b7280';

  return (
    <div
      id={node.event ? traceRowId(node.event.key) : undefined}
      data-selected={isSelected ? 'true' : undefined}
      className={clsx(
        'flex items-center group transition-colors min-h-[28px]',
        isSelected && QUIET_TEXT_ON_TINT,
        isSelected
          ? 'bg-[color-mix(in_oklab,var(--color-accent)_14%,transparent)] outline outline-1 outline-[var(--color-accent)]'
          : 'hover:bg-[var(--color-bg-sunken)]',
      )}
    >
      {/* Label column */}
      <div
        className="shrink-0 flex items-center gap-1 pr-2 truncate"
        style={{ width: '240px', paddingLeft: `${node.depth * 14 + 8}px` }}
      >
        {hasChildren ? (
          <button
            tabIndex={tabIndex}
            onClick={() => onToggle(node.id)}
            className="w-3 h-3 flex items-center justify-center text-[var(--color-text-faint)] hover:text-[var(--color-text)] shrink-0 text-[8px]"
            aria-label={isCollapsed ? 'expand' : 'collapse'}
          >
            {isCollapsed ? '▶' : '▼'}
          </button>
        ) : (
          <span className="w-3 shrink-0" />
        )}
        {/* A selectable row's button already names the outcome. */}
        <StatusMark
          tone={unknown ? 'neutral' : ok ? 'success' : 'failure'}
          label={selectable ? undefined : `Outcome: ${unknown ? 'unknown' : ok ? 'ok' : 'failed'}`}
        />
        {selectable ? (
          <button
            type="button"
            tabIndex={tabIndex}
            onClick={() => sync!.onSelect(node.event!.key)}
            aria-current={isSelected ? 'true' : undefined}
            aria-label={`${node.event!.label}, ${unknown ? 'outcome unknown' : ok ? 'ok' : 'failed'}${node.untimed ? ', start time not recorded' : ''}`}
            title={`${node.name}: select this event (also in Events)`}
            className={clsx(
              'text-xs font-mono truncate text-left rounded-sm focus:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-accent)]',
              isSelected ? 'text-[var(--color-text)] font-medium' : 'text-[var(--color-text-muted)] hover:text-[var(--color-text)] hover:underline',
            )}
          >
            {kindPrefix}{node.name}
          </button>
        ) : (
          <span
            className={clsx(
              'text-xs font-mono truncate',
              node.depth === 0 ? 'font-medium text-[var(--color-text)]' : 'text-[var(--color-text-muted)]',
            )}
            title={node.name}
          >
            {kindPrefix}{node.name}
          </span>
        )}
        {isSelectedParent && (
          <span
            className="shrink-0 text-[9px] uppercase tracking-wider text-[var(--color-accent)]"
            title="The selected event records this span as its parent_span_id"
          >
            parent of selected
          </span>
        )}
      </div>

      {/* Agent label column */}
      <div className="shrink-0 w-24 px-1 truncate">
        {node.agent && node.depth > 0 && (
          <span
            className="text-[9px] font-mono truncate"
            style={{ color: agentTextColor(agentColor) }}
            title={node.agent}
          >
            {node.agent}
          </span>
        )}
      </div>

      {/* Timeline bar — none for a call without a recorded start time */}
      <div className="flex-1 relative h-7 flex items-center">
        {node.untimed ? (
          <span className="text-[10px] italic text-[var(--color-text-faint)] px-1">start time not recorded</span>
        ) : (
          <div
            className={clsx('absolute h-3.5 rounded-sm opacity-75 group-hover:opacity-100 transition-opacity', barColor)}
            style={{ left: `${leftPct}%`, width: `${widthPct}%`, minWidth: '3px' }}
            title={`${node.name}: ${node.durationText} (offset ${node.startOffset}ms)${node.agent ? ` [${node.agent}]` : ''}`}
          />
        )}
      </div>
      {isSelected && sync!.onOpenDetail && (
        <button
          type="button"
          tabIndex={tabIndex}
          onClick={() => sync!.onOpenDetail!(node.event!.key)}
          className="shrink-0 text-[10px] text-[var(--color-accent)] hover:underline px-1"
        >
          Open in Events
        </button>
      )}

      {/* Duration */}
      <div className="shrink-0 text-[10px] font-mono text-[var(--color-text-faint)] tabular-nums w-16 text-right pr-2" title={node.timed ? undefined : node.durationText}>
        {node.timed ? node.durationText : 'unknown'}
      </div>
    </div>
  );
}

interface TraceWaterfallProps {
  trace: unknown[];
  modelCalls: unknown[];
  toolCalls: unknown[];
  /** Set when only the first records of the run are loaded. */
  part?: TracePart;
  /** Selection shared with the Events view (#268); omitted = read-only waterfall. */
  sync?: TraceSync;
}

export default function TraceWaterfall({ trace, modelCalls, toolCalls, part, sync }: TraceWaterfallProps) {
  const [collapsed, setCollapsed] = useState<Set<string>>(new Set());
  const [announcement, setAnnouncement] = useState('');

  const toggle = (id: string) => setCollapsed(prev => {
    const next = new Set(prev);
    if (next.has(id)) next.delete(id); else next.add(id);
    return next;
  });

  const rowEvents = sync?.rows;
  const { root, totalMs, agentColors, untimed, undrawn } = useMemo(
    () => buildTree(
      trace as RawSpan[],
      modelCalls as Record<string, unknown>[],
      toolCalls as Record<string, unknown>[],
      rowEvents,
    ),
    [trace, modelCalls, toolCalls, rowEvents],
  );

  // Follow the shared selection: show its row (expanding the root if it was
  // collapsed), scroll it into view and say so politely. Focus stays where it is.
  const selectedKey = sync?.selectedKey ?? '';
  const notDrawn = sync?.notDrawn ?? null;
  const rootId = root?.id ?? null;
  const selectedRow = useMemo(
    () => (selectedKey && root ? root.children.find(c => c.event?.key === selectedKey) ?? null : null),
    [selectedKey, root],
  );
  const rows = useMemo(() => visibleRows(root, collapsed), [root, collapsed]);
  const keys = useMemo(() => uniqueKeys(rows.map(node => `${node.kind}:${node.id}`)), [rows]);
  const total = useMemo(() => visibleRows(root, NONE_COLLAPSED).length, [root]);
  // By the whole tree, not by what is open: collapsing must not swap the list
  // under the focused button.
  const windowed = total > WINDOW_ABOVE;
  const selectedIndex = useMemo(() => (selectedRow ? rows.indexOf(selectedRow) : -1), [rows, selectedRow]);
  const textOf = useCallback((i: number) => {
    const { name, agent, event } = rows[i];
    return `${event?.label ?? ''}\n${name}\n${agent ?? ''}`;
  }, [rows]);
  const lastAnnounced = useRef('');
  useEffect(() => {
    if (!selectedKey) { lastAnnounced.current = ''; return; }
    if (selectedRow && rootId) {
      setCollapsed(prev => {
        if (!prev.has(rootId)) return prev;
        const next = new Set(prev);
        next.delete(rootId);
        return next;
      });
    }
    if (lastAnnounced.current === selectedKey) return;
    lastAnnounced.current = selectedKey;
    // Arriving with focus: the focused button already speaks the selection.
    if (selectedRow?.event && sync?.focusSelected) return;
    if (selectedRow?.event) {
      setAnnouncement(`Trace: ${selectedRow.event.label} selected${selectedRow.untimed ? ' (start time not recorded)' : ''}.`);
    } else if (notDrawn) {
      setAnnouncement(`Trace: the selected event is not drawn. ${notDrawn}`);
    }
  }, [selectedKey, selectedRow, rootId, notDrawn]);
  // Scroll once per new selection, after the row exists (the root may have
  // just been expanded); later collapse/expand clicks do not scroll back.
  const scrollPending = useRef<string | null>(null);
  useEffect(() => { scrollPending.current = selectedRow?.event?.key ?? null; }, [selectedRow]);
  useEffect(() => {
    const key = scrollPending.current;
    if (!key) return;
    const el = document.getElementById(traceRowId(key));
    if (!el) return;
    scrollPending.current = null;
    if (typeof el.scrollIntoView === 'function') el.scrollIntoView({ block: 'nearest' });
    if (sync?.focusSelected) {
      el.querySelector<HTMLButtonElement>('button[aria-current="true"]')?.focus();
      sync.onFocused?.();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selectedRow, collapsed]);

  const liveRegion = sync ? <p className="sr-only" aria-live="polite">{announcement}</p> : null;
  const notDrawnNote = sync && notDrawn ? (
    <p data-testid="trace-not-drawn" className="mb-2 rounded border border-[var(--color-border)] bg-[var(--color-bg-sunken)] p-2 text-xs text-[var(--color-text-muted)]">
      The selected event is not drawn here. {notDrawn}
      {sync.onOpenDetail && (
        <>
          {' '}
          <button type="button" className="text-[var(--color-accent)] hover:underline" onClick={() => sync.onOpenDetail!(selectedKey)}>
            Open it in Events
          </button>
        </>
      )}
    </p>
  ) : null;

  const spansNotLoaded = !!part && part.totals.spans > trace.length;
  if (!root) {
    return (
      <div>
        {liveRegion}
        {notDrawnNote}
        <div className="p-8 text-center">
          <p className="text-sm text-[var(--color-text-muted)]">
            {spansNotLoaded
              ? `The root span is not among the trace spans loaded so far (${loadedCount(trace.length, part.totals.spans)}), so the tree cannot be drawn yet. The Thread shows the loaded calls without it.`
              : trace.length === 0
              ? 'No trace spans recorded in this capsule.'
              : `${trace.length} span${trace.length === 1 ? ' is' : 's are'} recorded, but no root span, so the tree cannot be drawn.`}
          </p>
        </div>
      </div>
    );
  }

  const tickCount = 5;
  const ticks = Array.from({ length: tickCount + 1 }, (_, i) => ({
    pct: (i / tickCount) * 100,
    label: root.timed ? rulerLabel((totalMs * i) / tickCount, totalMs) : '',
    exact: root.timed ? `${Math.round((totalMs * i) / tickCount)}ms` : undefined,
  }));

  // Unique agents with colours for legend
  const agentEntries = [...agentColors.entries()];

  const drawRow = (node: SpanNode, tabIndex?: 0 | -1) => (
    <SpanRow
      key={`${node.kind}:${node.id}`}
      node={node}
      rootDuration={totalMs}
      isCollapsed={collapsed.has(node.id)}
      onToggle={toggle}
      agentColors={agentColors}
      sync={sync}
      tabIndex={tabIndex}
    />
  );
  // The windowed rows have a scroll bar beside them: keep the same room here,
  // so the ruler's ticks stay above the bars.
  const besideScrollBar = windowed && 'overflow-hidden [scrollbar-gutter:stable]';

  return (
    <div>
      {liveRegion}
      {notDrawnNote}
      {sync && (
        <p className="px-2 mb-1 text-[10px] text-[var(--color-text-muted)]" data-testid="trace-sync-help">
          Select a model or tool call to select the same event in Events; the link keeps it.
          A bar shows the recorded start and duration; its position is not a claim that one call caused another.
        </p>
      )}
      {untimed > 0 && (
        <p className="px-2 mb-2 text-[10px] text-[var(--color-text-muted)]" data-testid="trace-untimed">
          {untimed} call{untimed === 1 ? ' has' : 's have'} no recorded start time: listed last (model calls, then tool calls, each in file order), with no bar.
        </p>
      )}
      {undrawn > 0 && (
        <p className="px-2 mb-2 text-[10px] text-[var(--color-text-muted)]" data-testid="trace-undrawn">
          {undrawn} of {trace.length} {spansNotLoaded && 'loaded '}spans {undrawn === 1 ? 'is' : 'are'} not drawn: no {spansNotLoaded ? 'loaded' : 'recorded'} parent links {undrawn === 1 ? 'it' : 'them'} to the root span shown.
        </p>
      )}
      {/* Stats bar */}
      <div className="flex items-center gap-4 px-2 py-2 mb-2 text-[10px] font-mono text-[var(--color-text-faint)]">
        <span>total: <strong className="text-[var(--color-text)]">{root.timed ? `${totalMs}ms` : root.durationText}</strong></span>
        <span>spans: {loadedCount(trace.length, part?.totals.spans)}</span>
        <span>models: {loadedCount(modelCalls.length, part?.totals.modelCalls)}</span>
        <span>tools: {loadedCount(toolCalls.length, part?.totals.toolCalls)}</span>
      </div>

      {/* Legend */}
      <div className="flex items-center gap-4 px-2 mb-3 flex-wrap">
        <span className="flex items-center gap-1 text-[9px] text-[var(--color-text-faint)]">
          <span className="w-3 h-2 rounded-sm bg-[var(--color-status-success)] inline-block" /> span ok
        </span>
        <span className="flex items-center gap-1 text-[9px] text-[var(--color-text-faint)]">
          <span className="w-3 h-2 rounded-sm bg-[var(--color-status-failure)] inline-block" /> error
        </span>
        {modelCalls.length > 0 && (
          <span className="flex items-center gap-1 text-[9px] text-[var(--color-text-faint)]">
            <span className="w-3 h-2 rounded-sm bg-[var(--color-edge-attested-by)] inline-block" /> ◈ model call
          </span>
        )}
        {toolCalls.length > 0 && (
          <span className="flex items-center gap-1 text-[9px] text-[var(--color-text-faint)]">
            <span className="w-3 h-2 rounded-sm bg-[var(--color-edge-contains)] inline-block" /> ⚙ tool call
          </span>
        )}
        {agentEntries.map(([name, color]) => (
          <span key={name} className="flex items-center gap-1 text-[9px]" style={{ color: agentTextColor(color) }}>
            <span className="w-2 h-2 rounded-full inline-block" style={{ backgroundColor: color }} />
            {name}
          </span>
        ))}
      </div>

      {/* The columns need this width. On a phone they scroll sideways in here, not the open run. */}
      <div className="overflow-x-auto">
        <div className="min-w-[520px]">
          {/* Timeline ruler */}
          <div className={clsx('flex border-b border-[var(--color-border)] mb-1 pb-1 text-[9px] font-mono text-[var(--color-text-faint)]', besideScrollBar, windowed && 'h-5')}>
            <div className="shrink-0" style={{ width: '240px' }} />
            <div className="shrink-0 w-24" />
            <div className="flex-1 relative">
              {ticks.map(t => (
                <span
                  key={t.pct}
                  className="absolute transform -translate-x-1/2"
                  title={t.exact}
                  style={{ left: `${t.pct}%` }}
                >
                  {t.label}
                </span>
              ))}
            </div>
            <div className="shrink-0 w-16" />
          </div>

          {/* Column headers */}
          <div className={clsx('flex items-center text-[9px] font-mono text-[var(--color-text-faint)] uppercase tracking-wider px-2 py-1 border-b border-[var(--color-border)]', besideScrollBar)}>
            <div className="shrink-0" style={{ width: '240px' }}>span</div>
            <div className="shrink-0 w-24">agent</div>
            <div className="flex-1">timeline</div>
            <div className="shrink-0 w-16 text-right">dur</div>
          </div>

          {/* Span rows */}
          {windowed ? (
            <WindowedRows
              label="Trace rows"
              keys={keys}
              partial={!!part}
              rowHeight={ROW_PX}
              selectedKey={selectedKey}
              selectedIndex={selectedIndex}
              textOf={textOf}
              nameOf={i => rows[i].event?.label ?? rows[i].name}
              hasControl={i => rows[i].children.length > 0 || !!(sync && rows[i].event)}
              hiddenCount={total - rows.length}
              renderRow={(i, tabIndex) => (
                <div className="border-b border-[var(--color-border)]">{drawRow(rows[i], tabIndex)}</div>
              )}
            />
          ) : (
            <div className="divide-y divide-[var(--color-border)] rounded border border-[var(--color-border)] overflow-hidden mt-1">
              {rows.map(node => drawRow(node))}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
