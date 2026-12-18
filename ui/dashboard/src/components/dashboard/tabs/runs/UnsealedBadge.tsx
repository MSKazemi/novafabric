/** A capsule whose NovaSeal seal was removed: it is not verified. */
export default function UnsealedBadge() {
  return (
    <span className="text-2xs font-mono px-1.5 py-px rounded shrink-0 border border-[color-mix(in_oklab,var(--color-status-pending)_40%,transparent)] text-[var(--color-status-pending)]">
      unsealed
    </span>
  );
}
