import { useState, useMemo, useRef } from 'react';
import { clsx } from 'clsx';
import TraceWaterfall, { type TraceSync } from './TraceWaterfall';
import ConversationThread from './ConversationThread';
import AgentSwimlane from './AgentSwimlane';
import Button from '../ui/primitives/Button';

type TraceTab = 'waterfall' | 'thread' | 'swimlane';

interface ToolStat {
  toolName: string;
  count: number;
  avgMs: number;
}

function ToolAnalyticsStrip({ toolCalls }: { toolCalls: unknown[] }) {
  const stats = useMemo<ToolStat[]>(() => {
    const groups = new Map<string, { total: number; count: number }>();
    for (const raw of toolCalls) {
      const rec = raw as Record<string, unknown>;
      const name = (rec['tool_name'] as string) ?? 'unknown';
      const dur = (rec['duration_ms'] as number) ?? 0;
      const existing = groups.get(name);
      if (existing) {
        existing.total += dur;
        existing.count += 1;
      } else {
        groups.set(name, { total: dur, count: 1 });
      }
    }
    return [...groups.entries()]
      .map(([toolName, { total, count }]) => ({
        toolName,
        count,
        avgMs: Math.round(total / count),
      }))
      .sort((a, b) => b.count - a.count);
  }, [toolCalls]);

  if (stats.length === 0) return null;

  return (
    <div className="flex flex-wrap gap-1.5 px-3 py-2 border-t border-[var(--color-border)]">
      {stats.map(s => (
        <span
          key={s.toolName}
          className="bg-[var(--color-bg-sunken)] border border-[var(--color-border)] rounded px-2 py-1 text-[10px] font-mono text-[var(--color-text-muted)]"
          title={`${s.toolName}: ${s.count} call${s.count !== 1 ? 's' : ''}, avg ${s.avgMs}ms`}
        >
          {s.toolName} ({s.count}× · avg {s.avgMs}ms)
        </span>
      ))}
    </div>
  );
}

interface TraceViewProps {
  trace: unknown[];
  modelCalls: unknown[];
  toolCalls: unknown[];
  /** Selection shared with the Events view (#268); all three tabs follow it. */
  sync?: TraceSync;
}

export default function TraceView({ trace, modelCalls, toolCalls, sync }: TraceViewProps) {
  const [activeTab, setActiveTab] = useState<TraceTab>('waterfall');
  // #268 third slice — "Jump to first failure" moves focus to the selected
  // call once (the tab then says nothing more: the focused button speaks).
  const [focusJump, setFocusJump] = useState(false);
  const [jumpNote, setJumpNote] = useState('');
  const panelRef = useRef<HTMLDivElement>(null);

  const viewSync: TraceSync | undefined = sync && {
    ...sync,
    onSelect: key => { setFocusJump(false); sync.onSelect(key); },
    focusSelected: !!sync.focusSelected || focusJump,
    onFocused: () => { setFocusJump(false); sync.onFocused?.(); },
  };
  const callSync: TraceSync | undefined = viewSync && {
    ...viewSync,
    notDrawn: sync!.notDrawnInCalls !== undefined ? sync!.notDrawnInCalls : sync!.notDrawn,
  };
  const firstFailure = sync?.firstFailure;

  function jumpToFirstFailure() {
    if (!sync || firstFailure?.kind !== 'found') return;
    if (sync.selectedKey === firstFailure.key) {
      // Already selected: nothing changes, so the tab says nothing; go to it.
      const el = panelRef.current?.querySelector<HTMLElement>('[aria-current="true"]');
      if (el) {
        if (typeof el.scrollIntoView === 'function') el.scrollIntoView({ block: 'nearest', inline: 'nearest' });
        el.focus();
      } else {
        setJumpNote(`The first observed failure, ${firstFailure.label}, is already selected and is not drawn in this tab.`);
      }
      return;
    }
    setJumpNote('');
    setFocusJump(true);
    sync.onSelect(firstFailure.key);
  }

  function switchTab(id: TraceTab) {
    setFocusJump(false);
    setJumpNote('');
    setActiveTab(id);
  }

  const tabs: { id: TraceTab; label: string; desc: string }[] = [
    { id: 'waterfall', label: 'Waterfall', desc: 'Span tree + Gantt timeline (outcome coloring, agent labels)' },
    { id: 'thread',    label: 'Thread',    desc: 'Chronological model + tool call view with agent badges and expandable detail' },
    { id: 'swimlane',  label: 'Swimlane',  desc: 'One horizontal lane per agent — shows parallel execution' },
  ];

  return (
    <div>
      {/* Sub-tab bar */}
      <div className="flex items-center gap-0.5 mb-4 border-b border-[var(--color-border)] pb-0 -mb-px">
        {tabs.map(t => (
          <button
            key={t.id}
            onClick={() => switchTab(t.id)}
            title={t.desc}
            className={clsx(
              'px-4 py-2 text-xs font-medium border-b-2 transition-colors',
              activeTab === t.id
                ? 'border-[var(--color-accent)] text-[var(--color-text)]'
                : 'border-transparent text-[var(--color-text-muted)] hover:text-[var(--color-text)]',
            )}
          >
            {t.label}
          </button>
        ))}
        {firstFailure && (
          <div className="ml-auto flex items-center gap-2 pb-1" data-testid="trace-first-failure">
            {firstFailure.kind === 'found' ? (
              <Button
                size="sm"
                variant="secondary"
                onClick={jumpToFirstFailure}
                title="Select the earliest call, by recorded start time, whose recorded status is not success. The Events view and every trace tab show the same selection. Not a root cause."
              >
                Jump to first failure
              </Button>
            ) : (
              <p className="text-[10px] text-[var(--color-text-muted)]" data-testid="trace-no-failure">
                {firstFailure.message}
              </p>
            )}
          </div>
        )}
      </div>

      <div className="pt-2" ref={panelRef}>
        {sync && <p className="sr-only" aria-live="polite">{jumpNote}</p>}
        {activeTab === 'waterfall' && (
          <TraceWaterfall trace={trace} modelCalls={modelCalls} toolCalls={toolCalls} sync={viewSync} />
        )}
        {activeTab === 'thread' && (
          <ConversationThread modelCalls={modelCalls} toolCalls={toolCalls} sync={callSync} />
        )}
        {activeTab === 'swimlane' && (
          <AgentSwimlane modelCalls={modelCalls} toolCalls={toolCalls} sync={callSync} />
        )}
      </div>

      {toolCalls.length > 0 && <ToolAnalyticsStrip toolCalls={toolCalls} />}
    </div>
  );
}
