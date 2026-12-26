/**
 * Suggestions are one combobox with a popover: `SuggestInput` and the Runs filter
 * bar share components/ui/Combobox.tsx.
 *
 * Pinned here: arrow keys, Escape, focus staying in (and returning to) the field,
 * and a spoken result count that never turns "not loaded" into "none".
 */
import { fireEvent, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useState } from 'react';
import { describe, expect, it, vi } from 'vitest';
import FilterBar from '@/components/dashboard/tabs/runs/FilterBar';
import { SuggestInput } from '@/components/ui/SuggestInput';
import type { FilterSuggestResult } from '@/lib/api';

const RUNS = ['run-alpha', 'run-beta', 'run-gamma'];

function Field({ suggestions = RUNS, onEnter }: { suggestions?: string[]; onEnter?: () => void }) {
  const [value, setValue] = useState('');
  return <SuggestInput aria-label="Run" value={value} onChange={setValue} suggestions={suggestions} onEnter={onEnter} />;
}

const field = () => screen.getByRole('combobox', { name: 'Run' });
const names = () => screen.queryAllByRole('option').map(o => o.textContent);
const chosen = () => screen.queryByRole('option', { selected: true })?.textContent ?? null;
const announced = () => screen.getByTestId('combobox-count').textContent;

describe('SuggestInput is a combobox', () => {
  it('says whether its list is open, and owns that list', async () => {
    const user = userEvent.setup();
    render(<Field />);
    expect(field()).toHaveAttribute('aria-expanded', 'false');
    expect(field()).toHaveAttribute('aria-autocomplete', 'list');

    await user.click(field());
    expect(field()).toHaveAttribute('aria-expanded', 'true');
    expect(field()).toHaveAttribute('aria-controls', screen.getByRole('listbox', { name: 'Suggestions' }).id);
    expect(names()).toEqual(RUNS);
    // Focus stays in the field: the list is read through aria-activedescendant.
    expect(screen.queryAllByRole('button')).toEqual([]);
  });

  it('moves through the options with the arrow keys and wraps', async () => {
    const user = userEvent.setup();
    render(<Field />);
    await user.click(field());
    expect(chosen()).toBeNull();

    await user.keyboard('{ArrowDown}');
    expect(chosen()).toBe('run-alpha');
    expect(field()).toHaveAttribute('aria-activedescendant', screen.getByRole('option', { name: 'run-alpha' }).id);
    await user.keyboard('{ArrowUp}');
    expect(chosen()).toBe('run-gamma');
    await user.keyboard('{ArrowDown}');
    expect(chosen()).toBe('run-alpha');
    expect(field()).toHaveFocus();
  });

  it('takes the highlighted option on Enter, without submitting or firing onEnter', async () => {
    const user = userEvent.setup();
    const onEnter = vi.fn();
    const onSubmit = vi.fn((e: React.FormEvent) => e.preventDefault());
    render(<form onSubmit={onSubmit}><Field onEnter={onEnter} /></form>);
    await user.click(field());
    await user.keyboard('{ArrowDown}{ArrowDown}{Enter}');

    expect(field()).toHaveValue('run-beta');
    expect(field()).toHaveFocus();
    expect(screen.queryByRole('listbox')).toBeNull();
    expect(onEnter).not.toHaveBeenCalled();
    expect(onSubmit).not.toHaveBeenCalled();

    // With nothing highlighted, Enter is the form's again.
    await user.keyboard('{Enter}');
    expect(onEnter).toHaveBeenCalledTimes(1);
    expect(onSubmit).toHaveBeenCalledTimes(1);
  });

  it('closes on Escape, keeps focus, and lets the second Escape through', async () => {
    const user = userEvent.setup();
    const outer = vi.fn();
    render(<div onKeyDown={e => { if (e.key === 'Escape') outer(); }}><Field /></div>);
    await user.click(field());
    await user.keyboard('{ArrowDown}{Escape}');

    expect(screen.queryByRole('listbox')).toBeNull();
    expect(field()).toHaveFocus();
    expect(field()).toHaveValue('');
    expect(field()).not.toHaveAttribute('aria-activedescendant');
    expect(outer).not.toHaveBeenCalled();

    await user.keyboard('{Escape}');
    expect(outer).toHaveBeenCalledTimes(1);

    await user.keyboard('{ArrowDown}');
    expect(screen.getByRole('listbox')).toBeInTheDocument();
  });

  it('returns focus to the field after a pointer choice', async () => {
    const user = userEvent.setup();
    render(<Field />);
    await user.click(field());
    await user.click(screen.getByRole('option', { name: 'run-gamma' }));
    expect(field()).toHaveValue('run-gamma');
    expect(field()).toHaveFocus();
    expect(screen.queryByRole('listbox')).toBeNull();
  });

  it('closes when focus leaves the field', async () => {
    const user = userEvent.setup();
    render(<><Field /><button type="button">next</button></>);
    await user.click(field());
    await user.tab();
    expect(screen.getByRole('button', { name: 'next' })).toHaveFocus();
    expect(screen.queryByRole('listbox')).toBeNull();
  });

  it('announces how many results there are, and that the list is bounded to 8', async () => {
    const user = userEvent.setup();
    const many = Array.from({ length: 12 }, (_, i) => `run-${String(i).padStart(2, '0')}`);
    render(<Field suggestions={many} />);
    const region = screen.getByTestId('combobox-count');
    expect(region).toHaveAttribute('aria-live', 'polite');
    expect(announced()).toBe('');

    await user.click(field());
    expect(names()).toHaveLength(8);
    expect(announced()).toBe('Showing 8 of 12 suggestions. Type to narrow.');
    await user.keyboard('run-1');
    expect(announced()).toBe('2 suggestions');
    await user.keyboard('1');
    expect(announced()).toBe('1 suggestion');
    await user.keyboard('x');
    expect(announced()).toBe('No suggestions match.');
    fireEvent.blur(field());
    expect(announced()).toBe('');
  });

  it('claims no count when it has no suggestions to search', async () => {
    const user = userEvent.setup();
    render(<Field suggestions={[]} />);
    await user.click(field());
    await user.keyboard('run');
    expect(field()).toHaveAttribute('aria-expanded', 'false');
    expect(announced()).toBe('');
  });
});

describe('the filter suggestions use the same combobox', () => {
  const suggest = vi.fn(async (dimension: string): Promise<FilterSuggestResult> => ({
    dimension, values: ['gpt-4o', 'gpt-4o-mini'], truncated: true, since: '', until: '',
  }));

  it('announces the count, says the list is partial, and keeps focus through Escape', async () => {
    const user = userEvent.setup();
    const onApply = vi.fn();
    render(
      <FilterBar value="" onApply={onApply} scope="node" onScopeChange={() => {}}
        result={null} loading={false} error={null} suggest={suggest} />,
    );
    const box = screen.getByRole('combobox', { name: 'Filter runs' });
    await user.type(box, 'model:gp');
    await screen.findByRole('listbox', { name: 'Observed model values' });
    expect(announced()).toBe('2 suggestions. The list is partial.');

    await user.keyboard('{ArrowDown}{Escape}');
    expect(screen.queryByRole('listbox')).toBeNull();
    expect(box).toHaveFocus();
    expect(box).toHaveValue('model:gp');
    expect(onApply).not.toHaveBeenCalled();
  });
});
