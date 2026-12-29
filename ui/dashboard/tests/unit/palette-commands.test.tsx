/**
 * The command palette finds every `nova` command and says where it lives: on a screen, as a
 * form that builds the line to copy, or only in the CLI, with the reason. The commands and
 * their places come from `commandParity.json`, the descriptions from the command registry.
 */
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import parity from '@/components/dashboard/commands/commandParity.json';
import { COMMANDS } from '@/components/dashboard/commands/commandRegistry';
import { createCommandIndex, MAX_COMMAND_HITS } from '@/components/dashboard/commands/paletteIndex';
import CommandsTab from '@/components/dashboard/tabs/CommandsTab';
import CommandPalette, { type Command, type CommandHits } from '@/components/ui/CommandPalette';
import { notifyUrlStateChanged } from '@/lib/useUrlState';
import { TAB_LABEL } from '@/lib/tabRegistry';

type Entry = { status: string; tab?: string; reason?: string };
const PARITY = parity as Record<string, Entry>;
const NAMES = Object.keys(PARITY);

const openTab = vi.fn();
const openForm = vi.fn();
const find = createCommandIndex(openTab, openForm);
const labels = (query: string) => find(query).items.map((c) => c.label);

beforeEach(() => {
  // jsdom has no layout: the palette keeps its active row in view.
  Element.prototype.scrollIntoView = vi.fn();
  openTab.mockClear();
  openForm.mockClear();
});
afterEach(cleanup);

describe('the command index', () => {
  it('finds every command first by its name, with and without "nova"', () => {
    expect(NAMES.filter((name) => labels(name)[0] !== name)).toEqual([]);
    expect(NAMES.filter((name) => labels(name.slice('nova '.length))[0] !== name)).toEqual([]);
  });

  it('has every command of the registry', () => {
    expect(COMMANDS.map((c) => c.name).filter((name) => labels(name)[0] !== name)).toEqual([]);
  });

  it('finds every command by its description', () => {
    expect(COMMANDS.filter((c) => !labels(c.description).includes(c.name)).map((c) => c.name)).toEqual([]);
  });

  it('takes the words in any order, in any case and with extra spaces', () => {
    expect(labels('  INIT   seal ')).toContain('nova seal init');
    expect(labels('keyring login')).toEqual(['nova login']);
  });

  it('finds the command of a pasted line with arguments', () => {
    expect(labels('nova seal init --dir /tmp/x')[0]).toBe('nova seal init');
  });

  it('says the place of every command in words, and why when it is CLI only', () => {
    for (const name of NAMES) {
      const entry = PARITY[name]!;
      const hit = find(name).items[0]!;
      if (entry.status === 'real-panel') {
        expect(hit.place, name).toBe(`On a screen: ${TAB_LABEL[entry.tab as keyof typeof TAB_LABEL]}`);
      } else if (entry.status === 'builder-only' || entry.status === 'console-run') {
        expect(hit.place, name).toBe('Form: copy the command');
      } else {
        expect(hit.place, name).toBe('CLI only');
        expect(hit.reason, name).toBe(entry.reason);
      }
    }
  });

  it('goes to the screen of a command that has one, and to the form of any other', () => {
    for (const name of NAMES) {
      openTab.mockClear();
      openForm.mockClear();
      find(name).items[0]!.run();
      if (PARITY[name]!.status === 'real-panel') {
        expect(openTab.mock.calls, name).toEqual([[PARITY[name]!.tab]]);
        expect(openForm, name).not.toHaveBeenCalled();
      } else {
        expect(openForm.mock.calls, name).toEqual([[name]]);
        expect(openTab, name).not.toHaveBeenCalled();
      }
    }
  });

  it('only sends to a form that exists', () => {
    const forms = new Set(COMMANDS.map((c) => c.name));
    expect(NAMES.filter((name) => !forms.has(name))).toEqual([]);
  });

  it('lists a limited number and gives the true total', () => {
    const hits = find('nova');
    expect(hits.items).toHaveLength(MAX_COMMAND_HITS);
    expect(hits.total).toBe(NAMES.length);
  });

  it('has nothing for an empty query, a single letter or an unknown word', () => {
    for (const query of ['', ' ', 'a', 'no-such-command-xyz']) expect(find(query)).toEqual({ items: [], total: 0 });
  });
});

describe('the palette', () => {
  const views: Command[] = [
    { id: 'tab:seal', label: 'Seal', group: 'Provenance & Trust', run: vi.fn() },
    { id: 'tab:registry', label: 'Registry', group: 'Govern', cli: 'nova list', run: vi.fn() },
  ];
  const index = () => Promise.resolve(find);
  const type = (value: string) => fireEvent.change(screen.getByRole('combobox'), { target: { value } });
  const options = () => screen.getAllByRole('option');

  it('lists the views only until something is typed', async () => {
    const load = vi.fn(index);
    render(<CommandPalette commands={views} onClose={() => {}} index={load} />);
    await waitFor(() => expect(load).toHaveBeenCalledTimes(1));
    expect(options()).toHaveLength(views.length);
  });

  it('shows the name, the place, the description and the reason, and reads them out', async () => {
    render(<CommandPalette commands={views} onClose={() => {}} index={index} />);
    type('nova seal init');
    const hit = await screen.findByRole('option', { name: /^nova seal init\b/ });
    expect(hit).toHaveAttribute('aria-selected', 'true');
    expect(within(hit).getByText('CLI only')).toBeInTheDocument();
    expect(within(hit).getByText(`Why: ${PARITY['nova seal init']!.reason}`)).toBeInTheDocument();
    expect(hit).toHaveAccessibleName(
      `nova seal init CLI only ${COMMANDS.find((c) => c.name === 'nova seal init')!.description} Why: ${PARITY['nova seal init']!.reason}`,
    );
  });

  it('Enter goes to the highlighted command and closes', async () => {
    const onClose = vi.fn();
    render(<CommandPalette commands={views} onClose={onClose} index={index} />);
    type('nova seal init');
    await screen.findByRole('option', { name: /^nova seal init\b/ });
    fireEvent.keyDown(screen.getByRole('combobox'), { key: 'Enter' });
    expect(openForm).toHaveBeenCalledWith('nova seal init');
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it('keeps a view above the commands for a plain word, and below for a typed command', async () => {
    render(<CommandPalette commands={views} onClose={() => {}} index={index} />);
    type('seal');
    await screen.findAllByRole('option', { name: /^nova seal/ });
    expect(options()[0]).toHaveTextContent(/^Seal/);
    type('nova list');
    expect(options()[0]).toHaveTextContent(/^nova list/);
    expect(options().some((o) => /^Registry/.test(o.textContent ?? ''))).toBe(true);
  });

  it('says how many commands it left out', async () => {
    render(<CommandPalette commands={views} onClose={() => {}} index={index} />);
    type('nova');
    const text = `${MAX_COMMAND_HITS} of ${NAMES.length} commands shown. Add a word to narrow the list.`;
    await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent(text));
    expect(screen.getAllByText(text, { exact: false }).length).toBeGreaterThan(1);
  });

  it('keeps the highlighted entry when the commands arrive above it', async () => {
    let arrive!: (f: (query: string) => CommandHits) => void;
    const late = () => new Promise<(query: string) => CommandHits>((resolve) => { arrive = resolve; });
    const fuzzy: Command[] = [
      { id: 'x', label: 'sxexaxl one', run: vi.fn() },
      { id: 'y', label: 'sxexaxl two', run: vi.fn() },
    ];
    render(<CommandPalette commands={fuzzy} onClose={() => {}} index={late} />);
    type('seal');
    expect(screen.getByRole('status')).toHaveTextContent('searching for more');
    fireEvent.keyDown(screen.getByRole('combobox'), { key: 'ArrowDown' });
    arrive(find);
    await screen.findAllByRole('option', { name: /^nova seal/ });
    expect(screen.getByRole('option', { selected: true })).toHaveTextContent('sxexaxl two');
  });

  it('says so when the list of commands cannot be loaded, and still finds views', async () => {
    render(<CommandPalette commands={views} onClose={() => {}} index={() => Promise.reject(new Error('chunk'))} />);
    type('zz');
    await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('The list of nova commands could not be loaded.'));
    expect(screen.queryByText('No matches.')).toBeNull();
    type('seal');
    expect(options()[0]).toHaveTextContent(/^Seal/);
    expect(screen.getByRole('status')).toHaveTextContent('The list of nova commands could not be loaded.');
  });
});

describe('the Commands tab', () => {
  const heading = () => screen.getByRole('heading', { level: 2 });
  const address = () => new URLSearchParams(window.location.search);

  it('opens the form the address names', () => {
    window.history.replaceState({}, '', '/?tab=commands&cmd=nova+seal+init');
    render(<CommandsTab />);
    expect(heading()).toHaveTextContent('nova seal init');
  });

  it('follows the address while it is open, also from Coverage', async () => {
    window.history.replaceState({}, '', '/?tab=commands');
    render(<CommandsTab />);
    expect(heading()).toHaveTextContent(COMMANDS[0]!.name);
    window.history.replaceState({}, '', '/?tab=commands&cmd=nova+login');
    notifyUrlStateChanged();
    await waitFor(() => expect(heading()).toHaveTextContent('nova login'));
  });

  it('writes the chosen form to the address, and clears it when the tab is left', () => {
    window.history.replaceState({}, '', '/?tab=commands');
    const { unmount } = render(<CommandsTab />);
    fireEvent.click(within(screen.getByRole('navigation', { name: 'Command list' })).getByText('nova login'));
    expect(heading()).toHaveTextContent('nova login');
    expect(address().get('cmd')).toBe('nova login');
    window.history.replaceState({}, '', '/?tab=runs&cmd=nova+login');
    unmount();
    expect(address().get('cmd')).toBeNull();
  });
});
