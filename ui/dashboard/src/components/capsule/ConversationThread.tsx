import { useCallback, useState, useMemo } from 'react';
import { clsx } from 'clsx';
import {
  normalizeModelCall,
  normalizeToolCall,
  propagateAgents,
  agentTextColor,
  buildAgentColors,
  agentInitial,
  type NormalizedModelCall,
  type NormalizedToolCall,
} from '../../lib/traceUtils';
import { QUIET_TEXT_ON_TINT } from '../../lib/quietText';
import type { TraceRowEvent, TraceSync } from './TraceWaterfall';
import { callOutcome, cutLabel, durationText, statedPrompt } from './callFacts';
import { CallSelectionNotes, callRowId, outcomeWords, useCallSelection } from './callSelection';
import { WINDOW_ABOVE, uniqueKeys } from './rowFind';
import type { TracePart } from './tracePart';
import WindowedRows from './WindowedRows';
import EmptyState from '../ui/EmptyState';

// ─── Helpers ─────────────────────────────────────────────────────────────────

/** The part of a message the expanded call shows. */
function messageText(content: unknown): string {
  return (typeof content === 'string' ? content : JSON.stringify(content) ?? '').slice(0, 800);
}

// ─── Agent avatar ─────────────────────────────────────────────────────────────

function AgentAvatar({
  agent,
  color,
  outcome,
  letter,
}: {
  agent: string | undefined;
  color: string;
  outcome: TraceRowEvent['outcome'];
  letter: string;
}) {
  return (
    <div
      className="shrink-0 w-7 h-7 rounded-full flex items-center justify-center text-[10px] font-bold border-2 select-none"
      style={{
        background: `${color}22`,
        color: agentTextColor(color),
        borderColor: outcome === 'ok' ? color : outcome === 'failed' ? 'var(--color-status-failure)' : 'var(--color-text-faint)',
      }}
      title={agent ?? 'unknown agent'}
    >
      {letter}
    </div>
  );
}

// ─── Expandable detail area ───────────────────────────────────────────────────

function ExpandSection({ label, content }: { label: string; content: string }) {
  return (
    <div className="mt-2">
      <p className="text-[9px] uppercase tracking-wider text-[var(--color-text-faint)] mb-1">{label}</p>
      <pre className="text-[10px] font-mono text-[var(--color-text-muted)] bg-[var(--color-bg-sunken)] rounded border border-[var(--color-border)] p-2 overflow-x-auto whitespace-pre-wrap break-all leading-relaxed">
        {content}
      </pre>
    </div>
  );
}

// ─── Model bubble ─────────────────────────────────────────────────────────────

function ModelBubble({
  data,
  color,
  expanded,
  onToggle,
  tabIndex,
}: {
  data: NormalizedModelCall;
  color: string;
  expanded: boolean;
  onToggle: () => void;
  tabIndex?: 0 | -1;
}) {
  const outcome = callOutcome(data.raw);
  const prompt = statedPrompt(data.raw);
  const letter = data.agent ? agentInitial(data.agent) : 'M';
  const hasDetail = !!(data.completionPreview || data.messages.length > 0);

  return (
    <div className="flex gap-3">
      <AgentAvatar agent={data.agent} color={color} outcome={outcome} letter={letter} />
      <div className="flex-1 min-w-0">
        {/* Header row */}
        <button
          tabIndex={tabIndex}
          className="w-full text-left"
          onClick={hasDetail ? onToggle : undefined}
          title={hasDetail ? (expanded ? 'Collapse' : 'Expand details') : undefined}
        >
          <div className="flex items-baseline gap-2 flex-wrap mb-0.5">
            {/* Agent badge */}
            {data.agent && (
              <span
                className="text-[9px] font-medium px-1 py-px rounded"
                style={{ background: `${color}20`, color: agentTextColor(color) }}
              >
                {data.agent}
              </span>
            )}
            <span className="text-xs font-medium text-[var(--color-text)]">{data.model}</span>
            {data.system && <span className="text-[10px] text-[var(--color-text-faint)]">{data.system}</span>}
            <span className="text-[10px] font-mono text-[var(--color-text-faint)] tabular-nums">
              {durationText(data.raw)}
            </span>
            {/* Token counts */}
            {(data.inputTokens != null || data.outputTokens != null) && (
              <span className="text-[10px] font-mono text-[var(--color-text-faint)] tabular-nums">
                {data.inputTokens ?? '?'}↑ {data.outputTokens ?? '?'}↓ tok
              </span>
            )}
            {/* Cache indicator */}
            {data.cacheHit != null && (
              <span className={clsx(
                'text-2xs px-1 py-px rounded',
                data.cacheHit
                  ? 'bg-[var(--color-success-tint)] text-[var(--color-status-success)]'
                  : 'bg-[var(--color-bg-sunken)] text-[var(--color-text-faint)]',
              )}>
                {data.cacheHit ? 'cached' : 'no cache'}
              </span>
            )}
            {/* Finish reason */}
            {data.finishReason && (
              <span className={clsx(
                'text-[9px] uppercase tracking-wider px-1 py-px rounded font-medium',
                data.finishReason === 'stop'
                  ? 'bg-[color-mix(in_oklab,var(--color-status-success)_10%,transparent)] text-[var(--color-status-success)]'
                  : data.finishReason === 'tool_calls'
                  ? 'bg-[var(--color-bg-sunken)] text-[var(--color-text-muted)]'
                  : 'bg-[color-mix(in_oklab,var(--color-status-failure)_10%,transparent)] text-[var(--color-status-failure)]',
              )}>
                {data.finishReason}
              </span>
            )}
            {/* Status badge (when not success) */}
            {outcome !== 'ok' && (
              <span className={clsx(
                'text-[9px] uppercase tracking-wider px-1 py-px rounded font-medium',
                outcome === 'failed'
                  ? 'bg-[color-mix(in_oklab,var(--color-status-failure)_12%,transparent)] text-[var(--color-status-failure)]'
                  : 'bg-[var(--color-bg-sunken)] text-[var(--color-text-muted)]',
              )}>
                {outcome === 'failed' ? data.status : 'outcome unknown'}
              </span>
            )}
            {/* Expand chevron */}
            {hasDetail && (
              <span className="text-[10px] text-[var(--color-text-faint)] ml-auto">
                {expanded ? '▲' : '▼'}
              </span>
            )}
          </div>
          {/* Request metadata sub-line */}
          <p className="text-[10px] text-[var(--color-text-faint)]">
            {data.messages.length > 0 && (
              <span>{data.messages.length} msg{data.messages.length !== 1 ? 's' : ''}</span>
            )}
            {data.temperature != null && <span className="ml-2">temp {data.temperature}</span>}
            {data.maxTokens != null && <span className="ml-2">max {data.maxTokens} tok</span>}
            {data.phase && <span className="ml-2 italic">[{data.phase}]</span>}
          </p>
          {prompt && <p className="text-[10px] text-[var(--color-text-muted)] break-words">{prompt}</p>}
        </button>

        {/* Completion preview (always visible if present and short) */}
        {data.completionPreview && !expanded && (
          <div
            className="mt-1 rounded border border-[color-mix(in_oklab,var(--color-border)_80%,transparent)] bg-[var(--color-bg-sunken)] px-3 py-2 text-xs text-[var(--color-text)] font-sans leading-relaxed cursor-pointer"
            onClick={onToggle}
          >
            {data.completionPreview.length > 200
              ? data.completionPreview.slice(0, 200) + '…'
              : data.completionPreview}
          </div>
        )}

        {/* Expanded detail */}
        {expanded && (
          <div className="mt-2 space-y-2">
            {data.completionPreview && (
              <ExpandSection
                label={cutLabel('completion', data.completionPreview.length, data.completionChars)}
                content={data.completionPreview}
              />
            )}
            {data.messages.length > 0 && (() => {
              const last = data.messages[data.messages.length - 1];
              const content = messageText(last.content);
              return (
                <ExpandSection
                  label={`last message (${last.role})`}
                  content={content + (content.length >= 800 ? '…' : '')}
                />
              );
            })()}
          </div>
        )}
      </div>
    </div>
  );
}

// ─── Tool bubble ──────────────────────────────────────────────────────────────

function ToolBubble({
  data,
  color,
  expanded,
  onToggle,
  tabIndex,
}: {
  data: NormalizedToolCall;
  color: string;
  expanded: boolean;
  onToggle: () => void;
  tabIndex?: 0 | -1;
}) {
  const outcome = callOutcome(data.raw, data.resultError);
  const letter = data.agent ? agentInitial(data.agent) : 'T';

  const argsStr = data.arguments
    ? JSON.stringify(data.arguments, null, 2)
    : null;

  return (
    <div className="flex gap-3">
      <AgentAvatar agent={data.agent} color={color} outcome={outcome} letter={letter} />
      <div className="flex-1 min-w-0">
        <button tabIndex={tabIndex} className="w-full text-left" onClick={onToggle}>
          <div className="flex items-baseline gap-2 flex-wrap mb-0.5">
            {/* Agent badge */}
            {data.agent && (
              <span
                className="text-[9px] font-medium px-1 py-px rounded"
                style={{ background: `${color}20`, color: agentTextColor(color) }}
              >
                {data.agent}
              </span>
            )}
            <code className="min-w-0 text-xs font-mono font-medium text-[var(--color-text)] [overflow-wrap:anywhere]">
              {data.toolName}
            </code>
            {data.transport && (
              <span className="text-[10px] text-[var(--color-text-faint)]">{data.transport}</span>
            )}
            <span className="text-[10px] font-mono text-[var(--color-text-faint)] tabular-nums">
              {durationText(data.raw)}
            </span>
            {data.mutates === undefined && (
              <span className="text-[9px] uppercase tracking-wider text-[var(--color-text-faint)]">
                mutation not recorded
              </span>
            )}
            {data.mutates && (
              <span className="text-[9px] uppercase tracking-wider px-1 py-px rounded bg-[color-mix(in_oklab,var(--color-status-pending)_15%,transparent)] text-[var(--color-status-pending)]">
                mutating
              </span>
            )}
            <span className={clsx(
              'text-[9px] uppercase tracking-wider px-1 py-px rounded font-medium',
              outcome === 'ok'
                ? 'bg-[color-mix(in_oklab,var(--color-status-success)_10%,transparent)] text-[var(--color-status-success)]'
                : outcome === 'failed'
                ? 'bg-[color-mix(in_oklab,var(--color-status-failure)_10%,transparent)] text-[var(--color-status-failure)]'
                : 'bg-[var(--color-bg-sunken)] text-[var(--color-text-muted)]',
            )}>
              {outcome === 'unknown' ? 'outcome unknown' : data.status}
            </span>
            <span className="text-[10px] text-[var(--color-text-faint)] ml-auto">{expanded ? '▲' : '▼'}</span>
          </div>
          {/* Args preview (collapsed, one line) */}
          {!expanded && data.arguments && (
            <p className="text-[10px] font-mono text-[var(--color-text-faint)] truncate">
              {Object.entries(data.arguments)
                .map(([k, v]) => `${k}=${JSON.stringify(v)}`)
                .join(', ')}
            </p>
          )}
        </button>

        {/* Result preview (always visible when collapsed) */}
        {data.resultText && !expanded && (
          <div
            className="mt-1 rounded border border-[color-mix(in_oklab,var(--color-border)_80%,transparent)] bg-[var(--color-bg-sunken)] px-3 py-2 text-[10px] font-mono text-[var(--color-text-muted)] leading-relaxed cursor-pointer"
            onClick={onToggle}
          >
            {data.resultText.length > 200 ? data.resultText.slice(0, 200) + '…' : data.resultText}
          </div>
        )}

        {/* Expanded detail */}
        {expanded && (
          <div className="mt-2 space-y-2">
            {argsStr && <ExpandSection label="arguments" content={argsStr} />}
            {data.resultText && (
              <ExpandSection
                label={cutLabel('result', data.resultText.length, data.resultChars, data.resultParts)}
                content={data.resultText}
              />
            )}
          </div>
        )}
      </div>
    </div>
  );
}

// ─── Agent group divider ──────────────────────────────────────────────────────

function AgentDivider({ agent, color }: { agent: string; color: string }) {
  return (
    <div className="flex items-center gap-2 py-1">
      <div className="flex-1 h-px bg-[var(--color-border)]" />
      <span
        className="text-[9px] font-mono uppercase tracking-widest px-2 py-0.5 rounded-full border"
        style={{ color: agentTextColor(color), borderColor: `${color}40`, background: `${color}10` }}
      >
        {agent}
      </span>
      <div className="flex-1 h-px bg-[var(--color-border)]" />
    </div>
  );
}

// ─── Main component ───────────────────────────────────────────────────────────

interface ConversationThreadProps {
  modelCalls: unknown[];
  toolCalls: unknown[];
  /** Set when only the first records of the run are loaded. */
  part?: TracePart;
  /**
   * Selection shared with the Events view and the Waterfall (#268, third
   * slice); omitted = read-only thread, as before.
   */
  sync?: TraceSync;
}

const UNKNOWN = 'unattributed';
const UNKNOWN_COLOR = '#6b7280';

/** First guess of a call's height in the windowed list; each is measured once drawn. */
const CALL_PX = 96;

type EventItem =
  | { kind: 'model'; ts: number; data: NormalizedModelCall }
  | { kind: 'tool';  ts: number; data: NormalizedToolCall };

export default function ConversationThread({ modelCalls, toolCalls, part, sync }: ConversationThreadProps) {
  const [expanded, setExpanded] = useState<Set<string>>(new Set());

  const toggleExpand = (id: string) => setExpanded(prev => {
    const next = new Set(prev);
    if (next.has(id)) next.delete(id); else next.add(id);
    return next;
  });

  const { events, agentColors } = useMemo(() => {
    const normModels = (modelCalls as Record<string, unknown>[]).map(normalizeModelCall);
    const normTools = (toolCalls as Record<string, unknown>[]).map(normalizeToolCall);
    propagateAgents(normModels, normTools);

    const allAgents = [
      ...normModels.map(m => m.agent),
      ...normTools.map(t => t.agent),
    ].filter(Boolean) as string[];
    const colors = buildAgentColors(allAgents);

    const evs: EventItem[] = [
      ...normModels.map(m => ({ kind: 'model' as const, ts: m.startedMs, data: m })),
      ...normTools.map(t => ({ kind: 'tool' as const, ts: t.startedMs, data: t })),
    ];
    evs.sort((a, b) => {
      if (a.ts !== b.ts) return a.ts - b.ts;
      // stable: models before tools when same timestamp
      if (a.kind !== b.kind) return a.kind === 'model' ? -1 : 1;
      return 0;
    });

    return { events: evs, agentColors: colors };
  }, [modelCalls, toolCalls]);

  // #268 — follow the shared `?event=` selection. A call is matched to its
  // event by its record object (`data.raw`), as in the Waterfall.
  const rows = sync?.rows;
  const selectedKey = sync?.selectedKey ?? '';
  const drawn = useMemo<TraceRowEvent | null>(() => {
    if (!rows || !selectedKey) return null;
    for (const ev of events) {
      const row = rows.get(ev.data.raw);
      if (row?.key === selectedKey) return row;
    }
    return null;
  }, [rows, selectedKey, events]);
  const selectedIndex = useMemo(
    () => (drawn ? events.findIndex(ev => rows?.get(ev.data.raw) === drawn) : -1),
    [drawn, rows, events],
  );
  // The event key does not change when more calls are loaded; a position would.
  const keys = useMemo(
    () => uniqueKeys(events.map(({ kind, data }, i) => rows?.get(data.raw)?.key ?? `${kind}:${data.id || `#${i}`}`)),
    [events, rows],
  );
  const textOf = useCallback((i: number) => {
    const { kind, data } = events[i];
    const label = rows?.get(data.raw)?.label ?? '';
    // What the call shows, collapsed or expanded.
    const shown = kind === 'model'
      ? [data.model, data.system, data.completionPreview, data.finishReason, data.phase,
        messageText(data.messages.at(-1)?.content)]
      : [data.toolName, data.transport, data.arguments ? JSON.stringify(data.arguments) : '', data.resultText];
    return [label, data.agent, data.status, ...shown].filter(Boolean).join('\n');
  }, [events, rows]);
  const notDrawn = sync && selectedKey && !drawn
    ? (sync.notDrawn ?? 'The Thread lists recorded model and tool calls only.')
    : null;
  const announcement = useCallSelection('Thread', sync, drawn, notDrawn);
  const notes = <CallSelectionNotes view="Thread" sync={sync} announcement={announcement} notDrawn={notDrawn} />;

  if (events.length === 0) {
    return (
      <div>
        {notes}
        <EmptyState message="No model or tool calls recorded in this capsule." />
      </div>
    );
  }

  const windowed = events.length > WINDOW_ABOVE;

  const drawCall = (i: number, tabIndex?: 0 | -1) => {
    const ev = events[i];
    const id = ev.kind === 'model' ? ev.data.id : ev.data.id;
    const agent = (ev.kind === 'model' ? ev.data.agent : ev.data.agent) ?? UNKNOWN;
    const color = agentColors.get(agent) ?? UNKNOWN_COLOR;
    const isExpanded = expanded.has(keys[i]);

    const showDivider = i === 0 || agent !== (events[i - 1].data.agent ?? UNKNOWN);
    const rowEvent = rows?.get(ev.data.raw);
    const selectable = !!(sync && rowEvent);
    const isSelected = selectable && rowEvent!.key === selectedKey;

    return (
      <div key={id || i}>
        {/* Agent group divider when agent changes */}
        {showDivider && (
          <AgentDivider agent={agent} color={color} />
        )}

        <div
          id={rowEvent ? callRowId('Thread', rowEvent.key) : undefined}
          data-selected={isSelected ? 'true' : undefined}
          className={clsx(
            'rounded',
            isSelected && QUIET_TEXT_ON_TINT,
            isSelected && 'bg-[color-mix(in_oklab,var(--color-accent)_10%,transparent)] outline outline-1 outline-[var(--color-accent)] p-1',
          )}
        >
        {/* Timestamp, and the selection controls (#268) */}
        {(ev.ts > 0 || selectable) && (
          <div className="flex items-center gap-2 mb-1.5 pl-10">
            {ev.ts > 0 && (
              <span className="text-[9px] font-mono text-[var(--color-text-faint)]">
                {new Date(ev.ts).toISOString().slice(11, 23)}
              </span>
            )}
            {selectable && (
              <button
                type="button"
                tabIndex={tabIndex}
                onClick={() => sync!.onSelect(rowEvent!.key)}
                aria-current={isSelected ? 'true' : undefined}
                aria-label={`Select ${rowEvent!.label}, ${outcomeWords(rowEvent!.outcome)}`}
                className={clsx(
                  'text-[10px] rounded-sm px-1 focus:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-accent)]',
                  isSelected ? 'text-[var(--color-text)] font-medium' : 'text-[var(--color-accent)] hover:underline',
                )}
              >
                Select
              </button>
            )}
            {isSelected && (
              // Visual only: aria-current on the Select button already says it.
              <span aria-hidden="true" className="text-[9px] uppercase tracking-wider text-[var(--color-accent)]">selected</span>
            )}
            {isSelected && sync!.onOpenDetail && (
              <button
                type="button"
                tabIndex={tabIndex}
                onClick={() => sync!.onOpenDetail!(rowEvent!.key)}
                className="text-[10px] text-[var(--color-accent)] hover:underline rounded-sm px-1 focus:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-accent)]"
              >
                Open in Events
              </button>
            )}
          </div>
        )}

        {ev.kind === 'model' ? (
          <ModelBubble
            data={ev.data}
            color={color}
            expanded={isExpanded}
            tabIndex={tabIndex}
            onToggle={() => toggleExpand(keys[i])}
          />
        ) : (
          <ToolBubble
            data={ev.data}
            color={color}
            expanded={isExpanded}
            tabIndex={tabIndex}
            onToggle={() => toggleExpand(keys[i])}
          />
        )}
        </div>

        {/* Connector line between events in same agent group */}
        {i < events.length - 1 && (
          <div className="ml-3.5 mt-2 w-px h-3 bg-[var(--color-border)]" aria-hidden="true" />
        )}
      </div>
    );
  };

  return (
    <div className="space-y-3 py-2">
      {notes}
      {sync && (
        <p className="text-[10px] text-[var(--color-text-muted)]" data-testid="thread-sync-help">
          <strong>Select</strong> on a call selects the same event in Events and the other trace tabs; the link keeps it.
        </p>
      )}
      {windowed ? (
        <WindowedRows
          label="Calls"
          keys={keys}
          partial={!!part}
          rowHeight={CALL_PX}
          measured
          selectedKey={selectedKey}
          selectedIndex={selectedIndex}
          textOf={textOf}
          nameOf={i => {
            const { kind, data } = events[i];
            return rows?.get(data.raw)?.label ?? (kind === 'model' ? data.model : data.toolName);
          }}
          hasControl={() => true}
          searchNote="Of a long text, only the part shown here is searched."
          renderRow={(i, tabIndex) => <div className="px-1 pt-1 pb-2">{drawCall(i, tabIndex)}</div>}
        />
      ) : events.map((_, i) => drawCall(i))}
    </div>
  );
}
