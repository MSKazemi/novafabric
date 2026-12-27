import type { ReactNode } from 'react';

interface EmptyStateProps {
  message: ReactNode;
  hint?: ReactNode;
  cliCommand?: string;
  icon?: ReactNode;
  /** Call to action rendered under the hint (e.g. a Button). */
  action?: ReactNode;
  /** `line` is one sentence in the place of a list or a section inside a card or a table. */
  variant?: 'bordered' | 'fill' | 'inline' | 'line';
  className?: string;
  role?: 'status' | 'note';
  testId?: string;
}

export default function EmptyState({
  message,
  hint,
  cliCommand,
  icon,
  action,
  variant = 'bordered',
  className = '',
  role,
  testId,
}: EmptyStateProps) {
  if (variant === 'line') {
    return <p role={role} data-testid={testId} className={`text-xs text-[var(--color-state-empty)] ${className}`}>{message}</p>;
  }

  const resolvedHint: ReactNode = hint ?? (
    cliCommand
      ? (
        <>
          Run{' '}
          <code className="px-1.5 py-0.5 rounded bg-[var(--color-bg-raised)] font-mono text-[var(--color-text)]">
            {cliCommand}
          </code>
        </>
      )
      : null
  );

  const iconEl = icon ? (
    <div className="w-10 h-10 mx-auto mb-3 rounded-lg border border-[color-mix(in_oklab,var(--color-accent)_20%,transparent)] bg-[color-mix(in_oklab,var(--color-accent)_8%,transparent)] flex items-center justify-center text-lg select-none" aria-hidden="true">
      {icon}
    </div>
  ) : null;

  const inner = (
    <>
      {iconEl}
      <p className="text-sm text-[var(--color-state-empty)]">{message}</p>
      {resolvedHint && (
        <p className="mt-2 text-xs text-[var(--color-text-faint)]">{resolvedHint}</p>
      )}
      {action && <div className="mt-4 flex justify-center">{action}</div>}
    </>
  );

  if (variant === 'inline') {
    return <div className={`p-4 text-center ${className}`}>{inner}</div>;
  }

  if (variant === 'fill') {
    return (
      <div className={`flex flex-col items-center justify-center h-full gap-1 text-center px-6 ${className}`}>
        {inner}
      </div>
    );
  }

  // bordered (default)
  return (
    <div className={`rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-sunken)] p-8 text-center ${className}`}>
      {inner}
    </div>
  );
}
