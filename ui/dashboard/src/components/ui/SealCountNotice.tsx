/**
 * Says how many of the runs behind a summed or listed answer have a seal that does
 * not verify, and how many sealed runs were not checked. Renders nothing when the
 * response carries neither count.
 */
export interface SealCounts {
  seal_invalid_count?: number;
  seal_unchecked_count?: number;
}

export default function SealCountNotice({ source }: { source: SealCounts | null | undefined }) {
  const invalid = source?.seal_invalid_count ?? 0;
  const unchecked = source?.seal_unchecked_count ?? 0;
  if (!invalid && !unchecked) return null;
  return (
    <div
      role="alert"
      className="text-xs text-[var(--color-status-failure)] bg-[color-mix(in_oklab,var(--color-status-failure)_8%,transparent)] border border-[color-mix(in_oklab,var(--color-status-failure)_25%,transparent)] rounded px-3 py-2"
    >
      {invalid > 0 && (
        <p>
          {invalid} {invalid === 1 ? 'run has' : 'runs have'} a seal that does not verify. Do not
          rely on values read from {invalid === 1 ? 'it' : 'them'}.
        </p>
      )}
      {unchecked > 0 && (
        <p>
          {unchecked} sealed {unchecked === 1 ? 'run was' : 'runs were'} not checked.
        </p>
      )}
    </div>
  );
}
