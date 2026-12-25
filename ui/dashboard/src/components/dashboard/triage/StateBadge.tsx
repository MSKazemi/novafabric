/** One badge per record or data state. The word carries the meaning, not the colour. */
import Badge, { type BadgeTone } from '../../ui/primitives/Badge';
import type { DataState, RecordState } from './recordState';

// `pending` is the amber of --color-state-stale and --color-state-partial: look at this, it is not a failure.
const TONES: Record<RecordState | DataState, BadgeTone> = {
  active: 'pending',
  closed: 'neutral',
  unknown: 'info',
  stale: 'pending',
  incomplete: 'pending',
};

/** The state of one row. */
export default function StateBadge({ state }: { state: RecordState }) {
  return (
    <span data-testid="record-state">
      <Badge tone={TONES[state]}>{state}</Badge>
    </span>
  );
}

/** A state of the whole list. */
export function DataStateBadge({ state }: { state: DataState }) {
  return (
    <span data-testid={`data-state-${state}`}>
      <Badge tone={TONES[state]} dot>{state}</Badge>
    </span>
  );
}
