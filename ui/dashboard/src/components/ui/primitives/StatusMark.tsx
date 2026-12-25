/**
 * A small status mark whose SHAPE carries the state, so it can still be read
 * without colour (WCAG 1.4.1): check = success, cross = failure, dots = pending,
 * open ring = unknown or no judgement.
 *
 * Pass `label` when no text beside the mark says the state; without it the mark
 * is decorative.
 */
import { clsx } from 'clsx';

export type StatusTone = 'success' | 'failure' | 'pending' | 'neutral';

const TEXT: Record<StatusTone, string> = {
  success: 'text-[var(--color-status-success)]',
  failure: 'text-[var(--color-status-failure)]',
  pending: 'text-[var(--color-status-pending)]',
  neutral: 'text-[var(--color-text-faint)]',
};

const LINE = { fill: 'none', stroke: 'currentColor', strokeWidth: 2, strokeLinecap: 'round', strokeLinejoin: 'round' } as const;

const SHAPE = {
  success: <path d="M1.5 5.5L4 8L8.5 2" {...LINE} />,
  failure: <path d="M2 2L8 8M8 2L2 8" {...LINE} />,
  pending: <path d="M1.5 5H1.51M5 5H5.01M8.5 5H8.51" {...LINE} strokeWidth={2.4} />,
  neutral: <circle cx="5" cy="5" r="3.2" {...LINE} strokeWidth={1.5} />,
};

export default function StatusMark({ tone, label, size = 10, className }: {
  tone: StatusTone;
  label?: string;
  size?: number;
  className?: string;
}) {
  return (
    <span
      role={label ? 'img' : undefined}
      aria-label={label}
      aria-hidden={label ? undefined : true}
      title={label}
      className={clsx('inline-flex shrink-0', TEXT[tone], className)}
    >
      <svg width={size} height={size} viewBox="0 0 10 10" aria-hidden="true">{SHAPE[tone]}</svg>
    </span>
  );
}
