/**
 * AgentSwimlane — Gantt-style view with one horizontal lane per agent.
 *
 * Each model call and tool call is rendered as a bar in its agent's lane.
 * The x-axis is wall-clock time (ms from first event).
 * Bar colour encodes outcome: green = success, red = error/failure.
 *
 * Degrades gracefully: when no agent attribution is present all calls appear
 * in a single "root" lane.
 *
 * With a `sync` (#268, third slice) each bar is a button that selects its
 * event, shared with the Events view and the other trace tabs (`?event=`).
 * The chart is one Tab stop (roving tabindex): the arrow keys move between
 * bars (lane by lane, each lane in start order), Home/End jump to the ends,
 * Enter or Space selects.
 *
 * Bars are opaque and their label uses `--color-bg`, which contrasts with
 * both status fills in both themes (dark: 15.4:1 on success, 10.2:1 on
 * failure; light: 5.2:1 and 6.2:1).
 */
import { useEffect, useMemo, useState, type KeyboardEvent as ReactKeyboardEvent } from 'react';
import { clsx } from 'clsx';
import {
  normalizeModelCall,
  normalizeToolCall,
  propagateAgents,
  agentTextColor,
  buildAgentColors,
  agentInitial,
  minOf,
  type NormalizedModelCall,
  type NormalizedToolCall,
} from '../../lib/traceUtils';
import type { TraceRowEvent, TraceSync } from './TraceWaterfall';
import { callOutcome, durationText } from './callFacts';
import { CallSelectionNotes, callRowId, outcomeWords, useCallSelection } from './callSelection';
import { loadedCount, type TracePart } from './tracePart';
import StatusMark from '../ui/primitives/StatusMark';
import EmptyState from '../ui/EmptyState';

// ─── Types ────────────────────────────────────────────────────────────────────

type CallBar =
  | { kind: 'model'; data: NormalizedModelCall }
  | { kind: 'tool';  data: NormalizedToolCall };

interface Lane {
  agent: string;
  color: string;
  bars: CallBar[];
}

// ─── Helpers ──────────────────────────────────────────────────────────────────

const ROOT_LANE = 'root';
const FALLBACK_COLOR = '#6b7280';
const MIN_BAR_PX = 4;

const OUTCOME_FILL: Record<TraceRowEvent['outcome'], string> = {
  ok: 'bg-[var(--color-status-success)]',
  failed: 'bg-[var(--color-status-failure)]',
  unknown: 'bg-[var(--color-text-muted)]',
};

function outcomeOf(bar: CallBar): TraceRowEvent['outcome'] {
  return callOutcome(bar.data.raw, bar.kind === 'tool' && bar.data.resultError);
}

/** Above the bar, not in it: a bar can be 4 px wide. An ok bar has no mark. */
function BarMark({ outcome, leftPct }: { outcome: TraceRowEvent['outcome']; leftPct: number }) {
  if (outcome === 'ok') return null;
  return (
    <span
      data-bar-mark={outcome}
      aria-hidden="true"
      className="absolute top-0 flex pointer-events-none"
      style={{ left: `${leftPct}%` }}
    >
      <StatusMark tone={outcome === 'failed' ? 'failure' : 'neutral'} size={7} />
    </span>
  );
}

function callLabel(bar: CallBar): string {
  if (bar.kind === 'model') return bar.data.model || 'LLM';
  return bar.data.toolName || 'tool';
}

// ─── Tooltip ──────────────────────────────────────────────────────────────────

function barTitle(bar: CallBar): string {
  if (bar.kind === 'model') {
    const m = bar.data;
    const tokens = m.inputTokens != null || m.outputTokens != null
      ? ` | ${m.inputTokens ?? '?'}↑ ${m.outputTokens ?? '?'}↓ tok`
      : '';
    return `[${m.agent ?? 'root'}] ${m.model} — ${durationText(m.raw)}${tokens} — ${m.status}`;
  }
  const t = bar.data;
  return `[${t.agent ?? 'root'}] ${t.toolName} — ${durationText(t.raw)} — ${t.status}`;
}

// ─── Build lanes ─────────────────────────────────────────────────────────────

function buildLanes(
  modelCalls: Record<string, unknown>[],
  toolCalls: Record<string, unknown>[],
): { lanes: Lane[]; totalMs: number; t0: number } {
  const normModels = modelCalls.map(normalizeModelCall);
  const normTools  = toolCalls.map(normalizeToolCall);
  propagateAgents(normModels, normTools);

  const allAgents = [
    ...normModels.map(m => m.agent ?? ROOT_LANE),
    ...normTools.map(t => t.agent ?? ROOT_LANE),
  ];
  const agentColors = buildAgentColors(allAgents);

  const allTs = [
    ...normModels.map(m => m.startedMs),
    ...normTools.map(t => t.startedMs),
  ].filter(t => t > 0);

  if (allTs.length === 0) {
    return { lanes: [], totalMs: 0, t0: 0 };
  }

  const t0 = minOf(allTs);
  let maxEnd = 0;

  // Assign bars to lanes
  const laneMap = new Map<string, CallBar[]>();

  for (const m of normModels) {
    const key = m.agent ?? ROOT_LANE;
    if (!laneMap.has(key)) laneMap.set(key, []);
    laneMap.get(key)!.push({ kind: 'model', data: m });
    if (m.startedMs > 0) maxEnd = Math.max(maxEnd, m.startedMs - t0 + m.durationMs);
  }
  for (const t of normTools) {
    const key = t.agent ?? ROOT_LANE;
    if (!laneMap.has(key)) laneMap.set(key, []);
    laneMap.get(key)!.push({ kind: 'tool', data: t });
    if (t.startedMs > 0) maxEnd = Math.max(maxEnd, t.startedMs - t0 + t.durationMs);
  }

  const totalMs = maxEnd > 0 ? maxEnd : 1;

  // Sort bars in each lane by start time
  const lanes: Lane[] = [...laneMap.entries()]
    .sort(([a], [b]) => a.localeCompare(b))
    .map(([agent, bars]) => ({
      agent,
      color: agentColors.get(agent) ?? FALLBACK_COLOR,
      bars: bars.sort((a, b) => {
        const ta = a.kind === 'model' ? a.data.startedMs : a.data.startedMs;
        const tb = b.kind === 'model' ? b.data.startedMs : b.data.startedMs;
        return ta - tb;
      }),
    }));

  return { lanes, totalMs, t0 };
}

// ─── Components ───────────────────────────────────────────────────────────────

const LANE_HEIGHT = 36; // px
const LABEL_WIDTH = 160; // px

function Bar({
  bar,
  t0,
  totalMs,
  containerWidth,
  sync,
  tabKey,
}: {
  bar: CallBar;
  t0: number;
  totalMs: number;
  containerWidth: number;
  sync?: TraceSync;
  /** The one bar in the Tab order (roving tabindex). */
  tabKey?: string;
}) {
  const startedMs = bar.kind === 'model' ? bar.data.startedMs : bar.data.startedMs;
  const durationMs = bar.kind === 'model' ? bar.data.durationMs : bar.data.durationMs;
  // A call with no recorded start sits at the left edge: dashed and named, as
  // that place is not a time.
  const untimed = !(startedMs > 0);
  const offset = untimed ? 0 : startedMs - t0;
  const noStart = untimed ? ', start time not recorded' : '';
  const edge = untimed && 'border border-dashed border-[var(--color-text)]';

  const leftPct = totalMs > 0 ? (offset / totalMs) * 100 : 0;
  // The lane's width is the span of the timed calls: an untimed call cannot be measured
  // against it, and a long one would cover the timed bars. It gets the minimum width.
  const widthPct = !untimed && totalMs > 0 ? Math.max((durationMs / totalMs) * 100, 0) : 0;
  const minWidthPct = (MIN_BAR_PX / containerWidth) * 100;
  const finalWidthPct = Math.max(widthPct, minWidthPct);

  const label = callLabel(bar);
  const event = sync?.rows.get(bar.data.raw);
  const outcome = outcomeOf(bar);

  if (sync && event) {
    const isSelected = sync.selectedKey === event.key;
    return (
      <>
      <BarMark outcome={outcome} leftPct={leftPct} />
      <button
        type="button"
        id={callRowId('Swimlane', event.key)}
        data-selected={isSelected ? 'true' : undefined}
        aria-current={isSelected ? 'true' : undefined}
        aria-label={`${event.label}, ${outcomeWords(event.outcome)}${noStart}`}
        tabIndex={event.key === tabKey ? 0 : -1}
        onClick={() => sync.onSelect(event.key)}
        className={clsx(
          'absolute top-1/2 -translate-y-1/2 h-5 rounded flex items-center px-1 overflow-hidden hover:brightness-110 text-[var(--color-bg)]',
          'focus:outline-none focus-visible:z-20 focus-visible:ring-2 focus-visible:ring-offset-1 focus-visible:ring-[var(--color-text)]',
          OUTCOME_FILL[outcome],
          edge,
          isSelected && 'z-10 ring-2 ring-offset-1 ring-[var(--color-accent)]',
        )}
        style={{ left: `${leftPct}%`, width: `${finalWidthPct}%`, minWidth: `${MIN_BAR_PX}px` }}
        title={`${barTitle(bar)}${noStart} — select this event (also in Events)`}
      >
        <span className="text-[9px] font-mono text-[var(--color-bg)] truncate leading-none">{label}</span>
      </button>
      </>
    );
  }

  return (
    <>
    <BarMark outcome={outcome} leftPct={leftPct} />
    <div
      role="img"
      aria-label={`${label}, ${outcomeWords(outcome)}${noStart}`}
      className={clsx(
        'absolute top-1/2 -translate-y-1/2 h-5 rounded flex items-center px-1 overflow-hidden cursor-default hover:brightness-110',
        OUTCOME_FILL[outcome],
        edge,
      )}
      style={{ left: `${leftPct}%`, width: `${finalWidthPct}%`, minWidth: `${MIN_BAR_PX}px` }}
      title={`${barTitle(bar)}${noStart}`}
    >
      <span className="text-[9px] font-mono text-[var(--color-bg)] truncate leading-none">{label}</span>
    </div>
    </>
  );
}

function SwimlaneRow({
  lane,
  t0,
  totalMs,
  containerWidth,
  sync,
  tabKey,
}: {
  lane: Lane;
  t0: number;
  totalMs: number;
  containerWidth: number;
  sync?: TraceSync;
  tabKey?: string;
}) {
  return (
    <div className="flex items-stretch border-b border-[var(--color-border)] last:border-b-0">
      {/* Agent label */}
      <div
        className="shrink-0 flex items-center gap-1.5 px-2 border-r border-[var(--color-border)]"
        style={{ width: `${LABEL_WIDTH}px`, minHeight: `${LANE_HEIGHT}px` }}
      >
        <div
          className="w-5 h-5 rounded-full flex items-center justify-center text-[9px] font-bold shrink-0"
          style={{ background: `${lane.color}25`, color: agentTextColor(lane.color) }}
        >
          {agentInitial(lane.agent)}
        </div>
        <span
          className="text-[10px] font-mono truncate"
          style={{ color: agentTextColor(lane.color) }}
          title={lane.agent}
        >
          {lane.agent}
        </span>
        <span className="ml-auto text-[9px] text-[var(--color-text-faint)] shrink-0">
          {lane.bars.length}
        </span>
      </div>

      {/* Timeline track */}
      <div className="flex-1 relative" style={{ minHeight: `${LANE_HEIGHT}px` }}>
        {lane.bars.map((bar, i) => (
          <Bar
            key={i}
            bar={bar}
            t0={t0}
            totalMs={totalMs}
            containerWidth={containerWidth}
            sync={sync}
            tabKey={tabKey}
          />
        ))}
      </div>
    </div>
  );
}

// ─── Ruler ────────────────────────────────────────────────────────────────────

function Ruler({ totalMs, labelWidth }: { totalMs: number; labelWidth: number }) {
  const tickCount = 6;
  const ticks = Array.from({ length: tickCount + 1 }, (_, i) => ({
    pct: (i / tickCount) * 100,
    label: totalMs >= 1000
      ? `${((totalMs * i) / tickCount / 1000).toFixed(1)}s`
      : `${Math.round((totalMs * i) / tickCount)}ms`,
  }));

  return (
    <div className="flex border-b border-[var(--color-border)] text-[9px] font-mono text-[var(--color-text-faint)]">
      <div className="shrink-0 border-r border-[var(--color-border)]" style={{ width: `${labelWidth}px`, height: '20px' }} />
      <div className="flex-1 relative" style={{ height: '20px' }}>
        {ticks.map(t => (
          <span
            key={t.pct}
            className="absolute top-1 transform -translate-x-1/2"
            style={{ left: `${t.pct}%` }}
          >
            {t.label}
          </span>
        ))}
      </div>
    </div>
  );
}

// ─── Main export ──────────────────────────────────────────────────────────────

interface AgentSwimlaneProps {
  modelCalls: unknown[];
  toolCalls: unknown[];
  /** Set when only the first records of the run are loaded. */
  part?: TracePart;
  /**
   * Selection shared with the Events view and the Waterfall (#268, third
   * slice); omitted = read-only swimlane, as before.
   */
  sync?: TraceSync;
}

export default function AgentSwimlane({ modelCalls, toolCalls, part, sync }: AgentSwimlaneProps) {
  const { lanes, totalMs, t0 } = useMemo(
    () => buildLanes(
      modelCalls as Record<string, unknown>[],
      toolCalls as Record<string, unknown>[],
    ),
    [modelCalls, toolCalls],
  );

  // #268 — follow the shared `?event=` selection, matched by record object.
  const rows = sync?.rows;
  const selectedKey = sync?.selectedKey ?? '';
  const drawn = useMemo<TraceRowEvent | null>(() => {
    if (!rows || !selectedKey) return null;
    for (const lane of lanes) {
      for (const bar of lane.bars) {
        const row = rows.get(bar.data.raw);
        if (row?.key === selectedKey) return row;
      }
    }
    return null;
  }, [rows, selectedKey, lanes]);
  const notDrawn = sync && selectedKey && !drawn
    ? (sync.notDrawn ?? 'The Swimlane draws a bar only when at least one call has a recorded start time.')
    : null;
  const announcement = useCallSelection('Swimlane', sync, drawn, notDrawn);
  const notes = <CallSelectionNotes view="Swimlane" sync={sync} announcement={announcement} notDrawn={notDrawn} />;

  // Roving tabindex: the chart is one Tab stop, on the selected bar when it is
  // drawn, else on the bar the arrow keys last reached, else the first bar.
  const order = useMemo<string[]>(() => {
    if (!rows) return [];
    const keys: string[] = [];
    for (const lane of lanes) {
      for (const bar of lane.bars) {
        const row = rows.get(bar.data.raw);
        if (row) keys.push(row.key);
      }
    }
    return keys;
  }, [rows, lanes]);
  const [active, setActive] = useState('');
  useEffect(() => { if (drawn) setActive(drawn.key); }, [drawn]);
  const tabKey = order.includes(active) ? active : (order[0] ?? '');

  function onChartKey(e: ReactKeyboardEvent<HTMLDivElement>) {
    if (!sync || order.length === 0 || e.metaKey || e.ctrlKey || e.altKey) return;
    const at = Math.max(0, order.indexOf(tabKey));
    let to: number;
    if (e.key === 'ArrowRight' || e.key === 'ArrowDown') to = Math.min(order.length - 1, at + 1);
    else if (e.key === 'ArrowLeft' || e.key === 'ArrowUp') to = Math.max(0, at - 1);
    else if (e.key === 'Home') to = 0;
    else if (e.key === 'End') to = order.length - 1;
    else return;
    e.preventDefault();
    // Keep the keys in the chart: the Runs view binds keys to the run selection.
    e.stopPropagation();
    const key = order[to];
    setActive(key);
    document.getElementById(callRowId('Swimlane', key))?.focus();
  }

  if (lanes.length === 0) {
    return (
      <div>
        {notes}
        <EmptyState message="No model or tool calls with timestamps recorded in this capsule." />
      </div>
    );
  }

  const untimed = lanes.reduce((n, lane) => n + lane.bars.filter((bar) => !(bar.data.startedMs > 0)).length, 0);

  // Estimate container width for minimum bar width calculation.
  // We use a fixed estimate; CSS handles the actual rendering.
  const estimatedContainerWidth = 800;

  const hasMixedAgents = lanes.length > 1 || !lanes.some(l => l.agent === ROOT_LANE);

  return (
    <div>
      {notes}
      {untimed > 0 && (
        <p className="px-2 mb-2 text-[10px] text-[var(--color-text-muted)]" data-testid="swimlane-untimed">
          {untimed} call{untimed === 1 ? ' has' : 's have'} no recorded start time: the dashed bar{untimed === 1 ? '' : 's'} at
          the left edge {untimed === 1 ? 'is' : 'are'} not placed in time, and wall-clock does not count {untimed === 1 ? 'it' : 'them'}.
        </p>
      )}
      {/* Stats */}
      <div className="flex items-center gap-4 px-2 py-2 mb-2 text-[10px] font-mono text-[var(--color-text-faint)]">
        <span>agents: <strong className="text-[var(--color-text)]">{lanes.length}</strong></span>
        <span>models: {loadedCount(modelCalls.length, part?.totals.modelCalls)}</span>
        <span>tools: {loadedCount(toolCalls.length, part?.totals.toolCalls)}</span>
        <span>wall-clock{part && ' of the calls loaded'}: <strong className="text-[var(--color-text)]">
          {totalMs >= 1000 ? `${(totalMs / 1000).toFixed(2)}s` : `${totalMs}ms`}
        </strong></span>
      </div>

      {!hasMixedAgents && (
        <EmptyState variant="line" message={<>
          No agent attribution found — add <code className="font-mono">nova.agent.id</code> to model/tool call records or emit agent system prompts for automatic inference.
        </>} className="px-2 mb-2 italic" />
      )}

      {/* Legend */}
      <div className="flex flex-wrap items-center gap-x-4 gap-y-1 px-2 mb-2">
        <span className="flex items-center gap-1 text-[9px] text-[var(--color-text-faint)]">
          <span className="w-3 h-2 rounded bg-[var(--color-status-success)] inline-block" /> success
        </span>
        <span className="flex items-center gap-1 text-[9px] text-[var(--color-text-faint)]">
          <span className="w-3 h-2 rounded bg-[var(--color-status-failure)] inline-block" /> <StatusMark tone="failure" size={7} /> error
        </span>
        <span className="flex items-center gap-1 text-2xs text-[var(--color-text-faint)]">
          <span className="w-3 h-2 rounded bg-[var(--color-text-muted)] inline-block" /> <StatusMark tone="neutral" size={7} /> unknown
        </span>
        <span className="text-[9px] text-[var(--color-text-faint)]">
          {sync
            ? 'hover a bar for details; choose one to select that event in Events and the other trace tabs (keyboard: Tab into the chart, arrow keys move between bars, Enter selects)'
            : 'hover bar for details'}
        </span>
      </div>

      {/* Ruler + lanes */}
      <div
        className="rounded border border-[var(--color-border)] overflow-hidden"
        role={sync ? 'group' : undefined}
        aria-label={sync ? 'Calls by agent lane: arrow keys move between bars, Enter selects' : undefined}
        onKeyDown={sync ? onChartKey : undefined}
      >
        <Ruler totalMs={totalMs} labelWidth={LABEL_WIDTH} />
        {lanes.map(lane => (
          <SwimlaneRow
            key={lane.agent}
            lane={lane}
            t0={t0}
            totalMs={totalMs}
            containerWidth={estimatedContainerWidth}
            sync={sync}
            tabKey={tabKey}
          />
        ))}
      </div>
    </div>
  );
}
