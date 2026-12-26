import type { ReactNode } from 'react';
import { loadFailureKind } from '../../lib/loadFailure';
import Button from '../ui/primitives/Button';
import StatusPill from '../ui/primitives/StatusPill';

export function StatusDot({ status }: { status: string | null }) {
  return <StatusPill status={status} variant="dot" />;
}

/**
 * An action that failed or was refused. A read that failed uses `ui/LoadError.tsx`.
 * `compact` stands beside a form, `line` inside a row or a table cell.
 */
export function ErrorBox({ message, onRetry, size = 'block', id, testId, className = '' }: {
  message: ReactNode;
  onRetry?: () => void;
  size?: 'block' | 'compact' | 'line';
  id?: string;
  testId?: string;
  className?: string;
}) {
  const tone = typeof message === 'string' && loadFailureKind(message) === 'denied'
    ? 'text-[var(--color-state-denied)]'
    : 'text-[var(--color-state-error)]';
  if (size === 'line') {
    return <span role="alert" id={id} data-testid={testId} className={`text-xs [overflow-wrap:anywhere] ${tone} ${className}`}>{message}</span>;
  }
  const box = 'rounded border border-[color-mix(in_oklab,var(--color-status-failure)_30%,transparent)] bg-[var(--color-danger-tint)]';
  const space = size === 'compact' ? 'px-3 py-2 text-xs' : 'p-4 text-sm';
  return (
    <div role="alert" id={id} data-testid={testId} className={`${box} ${space} [overflow-wrap:anywhere] ${tone} ${className}`}>
      {size === 'block' ? <p>Error: {message}</p> : <p>{message}</p>}
      {onRetry && (
        <Button variant="danger" size="sm" className="mt-2" onClick={onRetry}>
          Retry
        </Button>
      )}
    </div>
  );
}

export function Loading() {
  // role=status + aria-live: screen readers hear that content is on its way,
  // and again when it is replaced, instead of silence.
  return <p role="status" aria-live="polite" className="p-6 text-sm text-[var(--color-state-loading)]">Loading…</p>;
}

export function SectionHeader({
  title, count, total, extra, action,
}: {
  title: string;
  count?: number;
  total?: number;
  extra?: string;
  action?: React.ReactNode;
}) {
  return (
    <div className="flex items-center justify-between gap-3 mb-4">
      <div className="flex items-baseline gap-2">
        <h2 className="text-sm font-medium text-[var(--color-text)]">{title}</h2>
        {count !== undefined && (
          <span className="text-xs font-mono text-[var(--color-text-faint)] tabular-nums">
            {count}{total !== undefined && total !== count ? ` / ${total}` : ''}
          </span>
        )}
        {extra && <span className="text-[10px] text-[var(--color-text-faint)] font-mono">{extra}</span>}
      </div>
      {action}
    </div>
  );
}
