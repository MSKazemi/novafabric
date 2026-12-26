/**
 * A button that is on or off: filters, ranges, modes. A new toggle gives it `pressed` and gets the
 * rest. `aria-pressed` is what a screen reader hears, and global.css draws the bar from it, so the
 * choice does not show by colour alone. No tinted ground: accent text on it loses contrast.
 *
 * For one choice of several with arrow keys, use SegmentedControl.
 */
import type { ButtonHTMLAttributes } from 'react';
import { clsx } from 'clsx';

export interface ToggleButtonProps extends Omit<ButtonHTMLAttributes<HTMLButtonElement>, 'aria-pressed'> {
  pressed: boolean;
}

export default function ToggleButton({ pressed, className, ...rest }: ToggleButtonProps) {
  return (
    <button
      type="button"
      {...rest}
      aria-pressed={pressed}
      className={clsx(
        'rounded border transition-colors',
        pressed
          ? 'border-[var(--color-accent)] text-[var(--color-accent)]'
          : 'border-[var(--color-border)] text-[var(--color-text-muted)] hover:border-[var(--color-border-strong)]',
        className,
      )}
    />
  );
}
