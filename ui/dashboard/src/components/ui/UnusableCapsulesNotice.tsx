/**
 * Says which capsules an answer left out because they could not be indexed.
 * Renders nothing when the response carries no `unusable_capsules`.
 */
import type { UnusableCapsules } from '../../lib/dashboardTypes';

export default function UnusableCapsulesNotice({ block }: { block: UnusableCapsules | undefined }) {
  if (!block || !block.total) return null;
  const more = block.total - block.capsule_ids.length;
  return (
    <div
      role="alert"
      className="text-xs text-[var(--color-status-failure)] bg-[color-mix(in_oklab,var(--color-status-failure)_8%,transparent)] border border-[color-mix(in_oklab,var(--color-status-failure)_25%,transparent)] rounded px-3 py-2 break-all"
    >
      {block.total} unusable {block.total === 1 ? 'capsule was' : 'capsules were'} skipped and{' '}
      {block.total === 1 ? 'is' : 'are'} not in this result: {block.capsule_ids.join(', ')}
      {more > 0 && ` and ${more} more`}
    </div>
  );
}
