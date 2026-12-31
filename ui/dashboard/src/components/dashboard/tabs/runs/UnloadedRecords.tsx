/**
 * Says which records of a long run have not been read yet, above every view of
 * it, and reads the next part on request (`useRunDetail`), up to the most the
 * view holds. Nothing when the run is whole.
 */
import type { FullCapsule } from '../../../../lib/api';
import LoadError from '../../../ui/LoadError';
import Button from '../../../ui/primitives/Button';
import { MAX_RECORDS, readUpTo, unloadedLists } from './runPages';
import type { RunRest } from './useRunDetail';
import OperationStatus from '@/components/ui/OperationStatus';

const fmt = (n: number) => n.toLocaleString('en-US');

export default function UnloadedRecords({ capsule, rest }: { capsule: FullCapsule; rest: RunRest }) {
  const lists = unloadedLists(capsule);
  const left = Math.max(0, ...lists.map(l => l.total)) - (readUpTo(capsule) ?? 0);
  return (
    <>
    {/* Outside the notice, which goes away with the last part: that end is said too. */}
    <OperationStatus busy={rest.loading} name="More records" done={rest.error === null && !rest.changed} />
    {lists.length > 0 && (
      <section
        aria-label="Records not loaded"
        data-testid="records-not-loaded"
        className="mb-3 rounded-lg border border-[color-mix(in_oklab,var(--color-status-pending)_40%,transparent)] bg-[var(--color-pending-tint)] p-3 space-y-1.5 text-xs text-[var(--color-text)]"
      >
        <p>
          This is a long run. Loaded so far:{' '}
          {lists.map((l, i) => (
            <span key={l.list}>{i > 0 ? ', ' : ''}{fmt(l.held)} of {fmt(l.total)} {l.noun}</span>
          ))}. The lists below show only what is loaded.
        </p>
        {rest.seeking && <p>The linked event is not among them yet; reading on to find it.</p>}
        {rest.error !== null && (
          <LoadError what="more records of this run" error={rest.error} />
        )}
        {rest.changed && (
          <p role="alert">The run changed while it was read, so its parts do not fit together. Read it again from the start.</p>
        )}
        {/* aria-disabled, not disabled: the button keeps focus while it loads. */}
        {rest.step === 0 && !rest.changed ? (
          <p role="status">
            This view holds no more than {fmt(MAX_RECORDS)} records of each list. The rest is in the run’s files:{' '}
            <code className="font-mono break-all">{capsule.capsule_path}</code>
          </p>
        ) : (
          <Button size="sm" variant="secondary" aria-disabled={rest.loading} onClick={rest.onLoad}>
            {rest.loading ? 'Loading more records…' : rest.changed ? 'Read the run again' : `Load ${fmt(Math.min(left, rest.step))} more records of each`}
          </Button>
        )}
      </section>
    )}
    </>
  );
}
