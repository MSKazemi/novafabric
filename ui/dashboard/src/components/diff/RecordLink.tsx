import {
  investigationHref,
  isValidRunId,
  parseEventParam,
  type InvestigationLinkContext,
  type InvestigationTarget,
} from '../../lib/investigationContext';
import { isPlainLeftClick } from '../dashboard/InvestigationLinks';
import type { StreamKey } from './alignedComparison';

export type OpenInvestigation = (target: InvestigationTarget, ctx: InvestigationLinkContext) => void;

/** The Run Explorer's event stream for each compared stream (`eventModel.ts`). */
const EVENT_STREAM: Record<StreamKey, string> = { model_calls: 'model', tool_calls: 'tool' };

/**
 * A record id as a link to that event of that run (`?run=&event=`). Plain text
 * when the run or the id cannot travel in a link.
 */
export default function RecordLink({ side, runId, stream, recordId, tabIndex, onOpen }: {
  /** How the view names the run: `A`, `B`, or its number among several. */
  side: string;
  runId: string;
  stream: StreamKey;
  recordId: string;
  tabIndex?: number;
  onOpen?: OpenInvestigation;
}) {
  const eventKey = parseEventParam(`${EVENT_STREAM[stream]}:${recordId}`);
  if (eventKey === null || !isValidRunId(runId)) return <>{recordId}</>;
  const ctx: InvestigationLinkContext = { runId, eventKey };
  return (
    <a
      href={investigationHref('events', ctx)}
      tabIndex={tabIndex}
      // Not hidden text: the cell's text stays the id, and a browser adds no space to the name.
      aria-label={`${recordId}: open in the events of run ${side}`}
      className="rounded text-[var(--color-accent)] underline decoration-dotted underline-offset-2 hover:decoration-solid focus-visible:outline-2 focus-visible:outline-[var(--color-accent)]"
      onClick={e => {
        // The row around a link is itself clickable.
        e.stopPropagation();
        if (!onOpen || !isPlainLeftClick(e)) return;
        e.preventDefault();
        onOpen('events', ctx);
      }}
    >
      {recordId}
    </a>
  );
}
