/**
 * The shared on/off button: a new toggle gives it `pressed` and gets the rest. The bar that shows it
 * without colour is drawn by global.css from `aria-pressed`, and measured in a browser
 * (tests/e2e/dashboard-a11y.spec.ts).
 */
import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import ToggleButton from '../../src/components/ui/primitives/ToggleButton';

const button = () => screen.getByRole('button', { name: 'all' });

describe('ToggleButton', () => {
  it.each([true, false])('says to a screen reader whether it is on: %s', (on) => {
    render(<ToggleButton pressed={on}>all</ToggleButton>);
    expect(button()).toHaveAttribute('aria-pressed', String(on));
  });

  it('takes the selected colours only while it is on', () => {
    const { rerender } = render(<ToggleButton pressed>all</ToggleButton>);
    expect(button()).toHaveClass('border-[var(--color-accent)]', 'text-[var(--color-accent)]');
    rerender(<ToggleButton pressed={false}>all</ToggleButton>);
    expect(button()).not.toHaveClass('border-[var(--color-accent)]');
    expect(button()).not.toHaveClass('text-[var(--color-accent)]');
  });

  it('is a plain button that keeps what the caller passes', () => {
    const onClick = vi.fn();
    render(<ToggleButton pressed onClick={onClick} title="Show all" className="px-2">all</ToggleButton>);
    fireEvent.click(button());
    expect(onClick).toHaveBeenCalledOnce();
    expect(button()).toHaveAttribute('type', 'button');
    expect(button()).toHaveAttribute('title', 'Show all');
    expect(button()).toHaveClass('px-2', 'border');
  });
});
