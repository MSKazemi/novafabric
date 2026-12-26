import type { ReactNode } from 'react';
import { loadFailureHeadline, loadFailureKind, loadFailureReason } from '../../lib/loadFailure';
import Button from './primitives/Button';

interface LoadErrorProps {
  /** What was read, as the end of "Could not load …": "the audit log", "tokens and roles". */
  what: string;
  /** The error, or the sentence a hook made of it. */
  error: unknown;
  /** The command that reads the same thing. */
  cli?: string;
  /** What the failure means for the rest of the view. */
  note?: ReactNode;
  /** An earlier read succeeded and its data is still on screen. */
  stale?: boolean;
  onRetry?: () => void;
  /** `bordered` when it stands in place of a whole view. */
  variant?: 'inline' | 'bordered';
}

const BOX = 'rounded border border-[color-mix(in_oklab,var(--color-status-failure)_30%,transparent)] bg-[var(--color-danger-tint)] p-4 ';

/**
 * A read that was refused or failed, shown as that. An empty or "not configured"
 * state is a claim about the data, and only a successful answer can make it.
 */
export default function LoadError({
  what, error, cli, note, stale = false, onRetry, variant = 'inline',
}: LoadErrorProps) {
  return (
    <div role="alert" className={`${variant === 'bordered' ? BOX : ''}text-xs leading-relaxed [overflow-wrap:anywhere]`}>
      <p className={loadFailureKind(error) === 'denied' ? 'text-[var(--color-state-denied)]' : 'text-[var(--color-state-error)]'}>
        {loadFailureHeadline(what, error, stale)}
      </p>
      <p className="text-[var(--color-text-muted)]">{loadFailureReason(error)}</p>
      {note && <p className="text-[var(--color-text-muted)]">{note}</p>}
      {cli && (
        <p className="text-[var(--color-text-faint)]">
          In a terminal: <code className="font-mono">{cli}</code>
        </p>
      )}
      {onRetry && (
        <Button size="sm" className="mt-2" onClick={onRetry} aria-label={`Retry loading ${what}`}>Retry</Button>
      )}
    </div>
  );
}
