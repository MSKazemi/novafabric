/** A sealed capsule whose seal does not verify. */
export default function SealInvalidBadge({ label = 'seal invalid' }: { label?: string }) {
  return (
    <span className="text-2xs font-mono px-1.5 py-px rounded shrink-0 border border-[color-mix(in_oklab,var(--color-status-failure)_40%,transparent)] text-[var(--color-status-failure)]">
      {label}
    </span>
  );
}
