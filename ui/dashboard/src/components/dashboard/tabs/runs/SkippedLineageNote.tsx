/** `skipped_lines` of a lineage answer: what the server left out, in words. */
export default function SkippedLineageNote({ count }: { count?: number }) {
  if (!count) return null;
  return (
    <p className="text-xs text-[var(--color-status-pending)]">
      {count} lineage line{count === 1 ? ' was' : 's were'} not shown (over 1 MB, or not a readable record).
    </p>
  );
}
