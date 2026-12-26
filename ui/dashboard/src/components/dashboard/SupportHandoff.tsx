import { useEffect, useRef, useState, type KeyboardEvent } from 'react';
import type { MissingExtra, SupportFailureKind } from '../../lib/supportFailure';

export type SupportContext = 'disconnected' | 'health' | 'missing-extra' | SupportFailureKind;

/** Intro copy per context. Never claims success; never asks for a token to be pasted. */
const INTRO: Record<SupportContext, string> = {
  disconnected: 'The dashboard is not connected. Check that nova serve --experimental is running, then retry with your current session token.',
  health: 'A health check failed or could not complete. The following commands can help investigate locally.',
  unauthorized: 'The server did not accept this session token (HTTP 401). It may have expired or belong to an earlier nova serve run. Check that the token matches the nova serve --experimental process that is running now.',
  forbidden: 'The server answered but refused this request (HTTP 403). The token may lack the permission it needs, or the address may not be one the server accepts: nova serve answers only to localhost, 127.0.0.1 or [::1].',
  timeout: 'The server did not answer in time. It may be busy, or it may not be running at this address. This does not confirm that a check failed.',
  'missing-extra': 'The server reports that one or more optional extras are not installed, so features that need them are unavailable here. This is not a failed check: many installs leave extras out on purpose. To enable one, install it in the Python environment that runs nova serve, then restart nova serve.',
};

/** At most this many install commands are listed, as `nova doctor --check-extras` does. */
const MAX_INSTALL_COMMANDS = 3;

interface SupportHandoffProps {
  context: SupportContext;
  /** Extras the doctor result reports as not installed; listed only in the `missing-extra` context. */
  missingExtras?: readonly MissingExtra[];
  /** Move focus to the panel heading when it appears (after a user-started check). */
  focusOnMount?: boolean;
  /** Escape inside the panel calls this; the caller returns focus to the control that ran the check. */
  onDismiss?: () => void;
}

/**
 * Read-only support handoff. Commands are static or built from a validated
 * extra name; the browser never executes them, reads local diagnostic files,
 * or sends the resulting archive anywhere.
 */
export default function SupportHandoff({ context, missingExtras = [], focusOnMount = false, onDismiss }: SupportHandoffProps) {
  const [copyMessage, setCopyMessage] = useState('');
  const copies = useRef(0);
  const headingRef = useRef<HTMLHeadingElement>(null);

  useEffect(() => {
    if (focusOnMount) headingRef.current?.focus();
  }, [focusOnMount]);

  const copyCommand = async (command: string) => {
    // Every other message ends with a no-break space, so that copying the same
    // command twice changes the region's text and is announced again (as CopyButton does).
    const again = ++copies.current % 2 === 0 ? '\u00a0' : '';
    try {
      await navigator.clipboard.writeText(command);
      setCopyMessage(`${command} copied.${again}`);
    } catch {
      setCopyMessage(`Clipboard unavailable. Select the command text and copy it manually.${again}`);
    }
  };

  const onKeyDown = (e: KeyboardEvent<HTMLElement>) => {
    if (e.key !== 'Escape' || !onDismiss) return;
    e.preventDefault();
    e.stopPropagation();
    onDismiss();
  };

  const extras = context === 'missing-extra' ? missingExtras : [];
  const listed = extras.slice(0, MAX_INSTALL_COMMANDS);
  const commands: Array<{ command: string; description: string }> = [
    ...listed.map(({ name, missing, install }) => ({
      command: install,
      description: missing.length > 0
        ? `Install the ${name} extra (not installed: ${missing.join(', ')}).`
        : `Install the ${name} extra.`,
    })),
    ...(context === 'missing-extra'
      ? [{ command: 'nova doctor --check-extras', description: 'List every optional extra and whether it is installed.' }]
      : []),
    { command: 'nova doctor --troubleshoot', description: 'Check your local installation, offline and read-only: what is known, and the next step.' },
    { command: 'nova support-bundle', description: 'Create an experimental, redacted diagnostic archive on your own computer.' },
  ];

  return (
    <section
      aria-label="Local troubleshooting"
      onKeyDown={onKeyDown}
      className="mt-4 rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-sunken)] p-3"
    >
      <h2
        ref={headingRef}
        tabIndex={-1}
        className="text-sm font-semibold text-[var(--color-text)] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--color-accent)]"
      >
        Troubleshoot locally
      </h2>
      <p className="mt-1 text-xs leading-relaxed text-[var(--color-text-muted)]">
        {INTRO[context]}
      </p>
      <ol className="mt-3 space-y-2">
        {commands.map(({ command, description }) => (
          <li key={command} className="rounded border border-[var(--color-border)] bg-[var(--color-bg)] px-3 py-2">
            <p className="text-xs text-[var(--color-text-muted)]">{description}</p>
            <div className="mt-1.5 flex flex-wrap items-center justify-between gap-2">
              <code className="select-all break-all text-xs text-[var(--color-text)]">{command}</code>
              <button
                type="button"
                aria-label={`Copy ${command}`}
                onClick={() => void copyCommand(command)}
                className="rounded border border-[var(--color-border-strong)] px-2.5 py-1.5 text-xs font-medium text-[var(--color-text)] hover:bg-[var(--color-bg-raised)] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--color-accent)]"
              >
                Copy
              </button>
            </div>
          </li>
        ))}
      </ol>
      {extras.length > listed.length && (
        <p className="mt-2 text-xs text-[var(--color-text-muted)]">
          {extras.length - listed.length} more optional {extras.length - listed.length === 1 ? 'extra is' : 'extras are'} not installed; nova doctor --check-extras lists them all.
        </p>
      )}
      <p className="mt-3 text-xs leading-relaxed text-[var(--color-text-muted)]">
        Commands run only if you paste them into a terminal. The support archive stays local; nothing is uploaded automatically.
        Review its contents, especially optional log entries, before choosing to share it. Redaction cannot guarantee every log is safe to disclose.
      </p>
      {onDismiss && (
        <p className="mt-2 text-xs text-[var(--color-text-muted)]">Press Escape to return to the control that ran this check.</p>
      )}
      <p role="status" aria-live="polite" className="mt-2 text-xs text-[var(--color-text-muted)]">{copyMessage}</p>
    </section>
  );
}
