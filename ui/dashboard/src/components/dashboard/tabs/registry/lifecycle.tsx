/**
 * Asset lifecycle helpers + status badge shared across the Registry tab split.
 * Extracted verbatim from the former RegistryTab monolith — behavior frozen.
 */
import { clsx } from 'clsx';

export function nextStatusFor(current: string): string {
  if (current === 'development') return 'staging';
  if (current === 'staging') return 'production';
  if (current === 'production') return 'archived';
  return 'staging';
}

/**
 * Where "Promote" on a selection moves an asset, or null when it leaves it alone. The next
 * step after production is archived, which is final and is not a promotion: it is taken one
 * asset at a time, in the dialog that names it. Nothing follows archived.
 */
export function bulkTargetFor(current: string): string | null {
  return current === 'production' || current === 'archived' ? null : nextStatusFor(current);
}

export function validTargetsFor(current: string): string[] {
  if (current === 'development') return ['staging', 'archived'];
  if (current === 'staging') return ['production', 'archived'];
  if (current === 'production') return ['archived'];
  if (current === 'archived') return ['staging'];
  return ['staging'];
}

export function StatusBadge({ status }: { status: string }) {
  const colors: Record<string, string> = {
    development: 'text-[var(--color-text-faint)] bg-[var(--color-bg-sunken)]',
    staging: 'text-[var(--color-status-pending)] bg-[color-mix(in_oklab,var(--color-status-pending)_12%,transparent)]',
    // A stage, not a result: green is kept for a check that passed.
    production: 'text-[var(--color-text)] bg-[var(--color-bg-sunken)] border border-[var(--color-border-strong)]',
    archived: 'text-[var(--color-text-faint)] bg-[var(--color-bg-sunken)]',
  };
  return (
    <span className={clsx('text-2xs uppercase tracking-wider px-1.5 py-px rounded font-medium', colors[status] ?? colors.development)}>
      {status}
    </span>
  );
}
