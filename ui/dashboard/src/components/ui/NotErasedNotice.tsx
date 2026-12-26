/**
 * A delete or key destruction that left data in configured stores (`not_erased` in the
 * response) or on the server's disk (`residue`), or keys that may be the same subject's
 * (`unreadable_keys`), the text of the destroyed key itself (`key_text_may_remain`), or copies of
 * it (`key_copies_may_remain`). It stays on
 * screen: a toast that fades would leave a partial erasure looking like a complete one.
 */
export const KEY_TEXT_MAY_REMAIN = 'Another program was reading the key store while the key was destroyed, so the text of '
  + 'the key may still be in its files. Stop every program that uses this home to clear it.';

export function unreadableKeysText(count: number): string {
  const one = count === 1;
  return `${count} other key${one ? '' : 's'} in the key store ${one ? 'has' : 'have'} a subject that cannot be read, and may be `
    + `${one ? 'a further key' : 'further keys'} of this subject. ${one ? 'It was' : 'They were'} not destroyed, so text encrypted `
    + `with ${one ? 'it' : 'them'} may still be readable.`;
}

export function keyCopiesText(count: number): string {
  return `${count} file${count === 1 ? '' : 's'} in dek-row-backups/ of the NovaFabric home may still hold a key of this `
    + 'subject. Check and delete there.';
}

export default function NotErasedNotice({ stores, residue, unreadableKeys = 0, keyTextMayRemain = false, keyCopies = 0, what, onDismiss }: {
  stores: string[] | undefined;
  /** Name of what a delete could not remove from the server's disk. */
  residue?: string;
  /** Keys that stay because their subject cannot be read. */
  unreadableKeys?: number;
  /** The text of the destroyed key may still be in the files of the key store. */
  keyTextMayRemain?: boolean;
  /** Files that may still hold a copy of the key. */
  keyCopies?: number;
  /** What did succeed, e.g. "Capsule run-1 deleted". */
  what: string;
  onDismiss?: () => void;
}) {
  const left = !!stores?.length || !!residue;
  if (!left && !unreadableKeys && !keyTextMayRemain && !keyCopies) return null;
  return (
    <div role="alert" className="text-xs text-[var(--color-status-warning)] bg-[color-mix(in_oklab,var(--color-status-warning)_8%,transparent)] border border-[color-mix(in_oklab,var(--color-status-warning)_25%,transparent)] rounded px-3 py-2 space-y-1">
      <p className="font-semibold">{left ? 'Erasure is incomplete.' : 'Erasure may be incomplete.'}</p>
      {residue && (
        <p>
          {what}, but some of its bytes are still on the server’s disk, in{' '}
          <span className="font-mono">{residue}</span>. Remove it there yourself.
        </p>
      )}
      {!!stores?.length && (
        <p>
          {what}, but data may remain in: <span className="font-mono">{stores.join(', ')}</span>.
          Remove it there yourself.
        </p>
      )}
      {unreadableKeys > 0 && <p>{unreadableKeysText(unreadableKeys)}</p>}
      {keyTextMayRemain && <p>{KEY_TEXT_MAY_REMAIN}</p>}
      {keyCopies > 0 && <p>{keyCopiesText(keyCopies)}</p>}
      {onDismiss && (
        <button type="button" onClick={onDismiss} className="underline">Dismiss</button>
      )}
    </div>
  );
}
