import { useState, useCallback, useEffect, useRef } from 'react';
import { clsx } from 'clsx';

interface CopyButtonProps {
  text: string;
  className?: string;
  label?: string;
}

/** How long the button shows "Copied" (and the announcement stays in the live region). */
export const COPIED_MS = 1600;
export const COPY_OK_MESSAGE = 'Copied to the clipboard.';
export const COPY_FAILED_MESSAGE = 'Clipboard unavailable. Select the text and copy it manually.';

/** One copy attempt, tied to the text it copied and to the click that made it. */
interface CopyOutcome {
  text: string;
  ok: boolean;
  seq: number;
}

/**
 * A copy-to-clipboard button. The result is announced to screen readers through
 * a polite live region that is always mounted (a region added together with its
 * text is often not spoken), and a failure says how to copy by hand.
 *
 * The message belongs to the text that was copied: it is derived during render,
 * so it shows only while that text is still the button's text. It is not
 * cleared by an effect (an effect that runs after the copy finished would erase
 * the message for the current text). The "Copied" state ends after `COPIED_MS`
 * through a timer that clears only its own click's outcome, so an earlier
 * click's timer cannot cut a later confirmation short. A failure stays until the
 * next click or until the text changes. A repeated copy of the same text
 * alternates a trailing no-break space, so the region's text still changes and
 * the result is announced again.
 *
 * The accessible name stays `<label> <text>` in every state, so the button can
 * still be found by the same name after a click; the result is spoken through
 * the live region instead of a name change, which screen readers do not read
 * for a focused button.
 *
 * The live region has no `status` role on purpose: views that hold many copy
 * buttons keep one `role="status"` region of their own.
 */
export default function CopyButton({ text, className, label = 'Copy' }: CopyButtonProps) {
  const [outcome, setOutcome] = useState<CopyOutcome | null>(null);
  const seqRef = useRef(0);
  const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  // Unmount only: stop a pending "Copied" timer.
  useEffect(() => () => {
    if (timerRef.current !== null) clearTimeout(timerRef.current);
  }, []);

  const current = outcome && outcome.text === text ? outcome : null;
  const copied = current?.ok === true;
  const failed = current?.ok === false;
  // Every other click ends the message with a no-break space, so copying the
  // same text twice still changes the live region and is announced again.
  const message = current
    ? `${current.ok ? COPY_OK_MESSAGE : COPY_FAILED_MESSAGE}${current.seq % 2 === 0 ? '\u00a0' : ''}`
    : '';

  const handleCopy = useCallback(async () => {
    const copiedText = text;
    const seq = ++seqRef.current;
    if (timerRef.current !== null) clearTimeout(timerRef.current);
    try {
      // Throws (and lands in the fallback) when the Clipboard API is missing too.
      await navigator.clipboard.writeText(copiedText);
      setOutcome({ text: copiedText, ok: true, seq });
      timerRef.current = setTimeout(() => {
        setOutcome(prev => (prev && prev.seq === seq ? null : prev));
      }, COPIED_MS);
    } catch {
      setOutcome({ text: copiedText, ok: false, seq });
    }
  }, [text]);

  return (
    <>
      <button
        type="button"
        onClick={handleCopy}
        aria-label={`${label} ${text}`}
        title={failed ? COPY_FAILED_MESSAGE : undefined}
        className={clsx(
          'inline-flex items-center gap-1.5 px-2 py-1 rounded text-xs font-medium transition-colors',
          'border border-[var(--color-border)] hover:border-[var(--color-border-strong)]',
          'text-[var(--color-text-muted)] hover:text-[var(--color-text)]',
          'bg-[var(--color-bg-raised)] hover:bg-[var(--color-bg)]',
          className,
        )}
      >
        {copied ? (
          <>
            <svg width="12" height="12" viewBox="0 0 12 12" fill="none" aria-hidden="true">
              <path d="M2 6.5L4.5 9L10 3" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" />
            </svg>
            Copied
          </>
        ) : (
          <>
            <svg width="12" height="12" viewBox="0 0 12 12" fill="none" aria-hidden="true">
              <rect x="3" y="3" width="6.5" height="6.5" rx="1" stroke="currentColor" strokeWidth="1.4" />
              <path d="M2 7.5V2.5C2 1.94772 2.44772 1.5 3 1.5H8" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" />
            </svg>
            {failed ? 'Copy manually' : label}
          </>
        )}
      </button>
      <span className="sr-only" aria-live="polite" aria-atomic="true" data-testid="copy-announcement">
        {message}
      </span>
    </>
  );
}
