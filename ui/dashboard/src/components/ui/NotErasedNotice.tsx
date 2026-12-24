/**
 * A delete or key destruction that left data in configured stores (`not_erased` in the
 * response). It stays on screen: a toast that fades would leave a partial erasure looking
 * like a complete one.
 */
export default function NotErasedNotice({ stores, what, onDismiss }: {
  stores: string[] | undefined;
  /** What did succeed, e.g. "Capsule run-1 deleted". */
  what: string;
  onDismiss?: () => void;
}) {
  if (!stores?.length) return null;
  return (
    <div role="alert" className="text-xs text-[var(--color-status-warning)] bg-[color-mix(in_oklab,var(--color-status-warning)_8%,transparent)] border border-[color-mix(in_oklab,var(--color-status-warning)_25%,transparent)] rounded px-3 py-2 space-y-1">
      <p>
        <span className="font-semibold">Erasure is incomplete.</span> {what}, but data may
        remain in: <span className="font-mono">{stores.join(', ')}</span>. Remove it there yourself.
      </p>
      {onDismiss && (
        <button type="button" onClick={onDismiss} className="underline">Dismiss</button>
      )}
    </div>
  );
}
