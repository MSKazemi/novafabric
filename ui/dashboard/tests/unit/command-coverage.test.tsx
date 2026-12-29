/**
 * The Coverage view of the Commands tab says, for every `nova` command, where it
 * lives in the dashboard: on a screen, as a form that builds the command to copy,
 * or only in the CLI, with the reason. Its numbers come from `commandParity.json`.
 */
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import parity from '@/components/dashboard/commands/commandParity.json';
import { COMMANDS } from '@/components/dashboard/commands/commandRegistry';
import readOperations from '@/components/dashboard/commands/consoleReadOperations.json';
import uploadOperations from '@/components/dashboard/commands/consoleUploadOperations.json';
import {
  CLASS_LABEL,
  coverageCounts,
  coverageRows,
  filterCoverage,
  RUNS_NOTE,
} from '@/components/dashboard/commands/coverage';
import CoverageView from '@/components/dashboard/commands/CoverageView';
import CommandsTab from '@/components/dashboard/tabs/CommandsTab';
import { ALL_TABS } from '@/lib/tabRegistry';

// Each render draws every command once before a filter applies: slow on a busy machine.
vi.setConfig({ testTimeout: 30_000 });

type Entry = { status: string; tab?: string; reason?: string };
const PARITY = parity as Record<string, Entry>;
const withStatus = (status: string): string[] =>
  Object.keys(PARITY).filter((command) => PARITY[command]!.status === status);

beforeEach(() => {
  window.history.replaceState({}, '', '/?tab=commands');
});
afterEach(cleanup);

/**
 * The view with only the rows that match `text`. A test that checks one row does not
 * need the other 394: finding a row by role in the whole table took seconds on a busy
 * machine and timed out there.
 */
function renderRowsOf(text: string, onOpenForm: (command: string) => void = () => {}) {
  window.history.replaceState({}, '', `/?tab=commands&cmdview=coverage&covq=${encodeURIComponent(text)}`);
  return render(<CoverageView onOpenForm={onOpenForm} />);
}

describe('coverage rows', () => {
  it('gives every command of the parity file exactly one known class', () => {
    const rows = coverageRows();
    expect(rows.map((row) => row.command).sort()).toEqual(Object.keys(PARITY).sort());
    expect(rows.filter((row) => row.cls === 'unclassified').map((row) => row.command)).toEqual([]);
  });

  it('counts each class as the parity file does', () => {
    const counts = coverageCounts(coverageRows());
    expect(counts.screen).toBe(withStatus('real-panel').length);
    expect(counts.form).toBe(withStatus('builder-only').length + withStatus('console-run').length);
    expect(counts.cli).toBe(withStatus('cli-only').length);
    expect(counts.screen + counts.form + counts.cli).toBe(Object.keys(PARITY).length);
  });

  it('names an existing tab for a command on a screen, and a reason for a CLI-only one', () => {
    const tabs = new Set<string>(ALL_TABS);
    for (const row of coverageRows()) {
      if (row.cls === 'screen') expect(tabs.has(row.tab ?? ''), row.command).toBe(true);
      if (row.cls === 'cli') expect((row.reason ?? '').length, row.command).toBeGreaterThan(10);
    }
  });

  it('has a form in the registry for every command it calls a form', () => {
    const forms = new Set(COMMANDS.map((cmd) => cmd.name));
    const missing = coverageRows()
      .filter((row) => row.cls === 'form' && !forms.has(row.command))
      .map((row) => row.command);
    expect(missing).toEqual([]);
  });

  it('filters by class, by family and by every word of the text', () => {
    const rows = coverageRows();
    expect(filterCoverage(rows, { cls: 'cli', family: '', q: '' })).toHaveLength(withStatus('cli-only').length);
    const seal = filterCoverage(rows, { cls: 'all', family: 'seal', q: '' });
    expect(seal.length).toBeGreaterThan(0);
    expect(seal.every((row) => row.command.startsWith('nova seal'))).toBe(true);
    const words = filterCoverage(rows, { cls: 'all', family: '', q: 'SEAL init' });
    expect(words.map((row) => row.command)).toEqual(['nova seal init', 'nova seal ratchet init']);
    expect(filterCoverage(rows, { cls: 'form', family: '', q: 'SEAL init' })).toEqual([]);
  });
});

describe('form commands that can also run on a server', () => {
  it('marks the console-run commands, and only those, and they stay forms', () => {
    const marked = coverageRows().filter((row) => row.runs);
    expect(marked.map((row) => row.command).sort()).toEqual(withStatus('console-run').sort());
    expect(new Set(marked.map((row) => row.cls))).toEqual(new Set(['form']));
    expect(marked.map((row) => row.command)).not.toContain('nova view list');
  });

  it('the parity file classes every served command without a panel as console-run', () => {
    const served = [...Object.keys(readOperations), ...Object.keys(uploadOperations)];
    const without = served.filter((name) => PARITY[name]?.status !== 'real-panel');
    expect(withStatus('console-run').sort()).toEqual(without.sort());
    // The commands that can run; those that are on a screen already are not marked.
    expect(Object.keys(readOperations).length).toBe(66);
    expect(Object.keys(uploadOperations).length).toBe(14);
    expect(without.length).toBe(50);
  });

  it('a command on a screen or in the CLI only is never marked', () => {
    const rows = coverageRows({
      'nova a': { status: 'real-panel', tab: 'diff' },
      'nova b': { status: 'cli-only', reason: 'x' },
      'nova c': { status: 'console-run' },
      'nova d': { status: 'builder-only' },
    });
    expect(rows.filter((row) => row.runs).map((row) => row.command)).toEqual(['nova c']);
    expect(rows.map((row) => row.cls)).toEqual(['screen', 'cli', 'form', 'form']);
  });

  it('the view says so in the row, and the text filter finds these rows', () => {
    renderRowsOf('nova label get');
    const row = screen.getByRole('row', { name: /nova label get\b/ });
    expect(within(row).getByText(RUNS_NOTE)).toBeTruthy();
    cleanup();
    renderRowsOf('nova diff');
    expect(within(screen.getByRole('row', { name: /^nova diff\b/ })).queryByText(RUNS_NOTE)).toBeNull();
    cleanup();
    renderRowsOf('--console-read');
    // The header row and the forms that can run.
    expect(screen.getAllByRole('row').length).toBe(51);
  });
});

describe('the Coverage view', () => {
  it('says the three counts in one sentence and never shows an internal class name', () => {
    render(<CoverageView onOpenForm={() => {}} />);
    const counts = coverageCounts(coverageRows());
    const total = Object.keys(PARITY).length;
    expect(
      screen.getByText(
        `${total} commands: ${counts.screen} on a screen, ${counts.form} as a form, ${counts.cli} CLI only.`,
      ),
    ).toBeTruthy();
    const text = document.body.textContent ?? '';
    for (const internal of ['builder-only', 'real-panel', 'cli-only']) expect(text).not.toContain(internal);
  });

  it('shows the class of each command as words', () => {
    renderRowsOf('nova serve');
    const row = screen.getByRole('row', { name: /nova serve\b/ });
    expect(within(row).getByText(CLASS_LABEL.cli)).toBeTruthy();
    expect(within(row).getByText(PARITY['nova serve']!.reason!)).toBeTruthy();
  });

  it('links a command on a screen to its tab', () => {
    renderRowsOf('nova diff');
    const row = screen.getByRole('row', { name: /nova diff\b/ });
    const link = within(row).getByRole('link', { name: 'Open Diff' });
    expect(link.getAttribute('href')).toBe('?tab=diff');
  });

  it('opens the tab without a page load and tells the app with a popstate', () => {
    renderRowsOf('nova diff');
    const seen = vi.fn();
    window.addEventListener('popstate', seen);
    const row = screen.getByRole('row', { name: /nova diff\b/ });
    fireEvent.click(within(row).getByRole('link', { name: 'Open Diff' }));
    window.removeEventListener('popstate', seen);
    expect(window.location.search).toBe('?tab=diff');
    expect(seen).toHaveBeenCalledTimes(1);
  });

  it('opens the form of a form-only command', () => {
    const opened = vi.fn();
    const command = withStatus('builder-only')[0]!;
    renderRowsOf(command, opened);
    const row = screen.getByRole('row', { name: new RegExp(`${command}\\b`) });
    fireEvent.click(within(row).getByRole('button', { name: `Open form for ${command}` }));
    expect(opened).toHaveBeenCalledWith(command);
  });

  it('offers the form of a CLI-only command too, beside the reason', () => {
    const opened = vi.fn();
    renderRowsOf('nova serve', opened);
    const row = screen.getByRole('row', { name: /nova serve\b/ });
    fireEvent.click(within(row).getByRole('button', { name: 'Open form for nova serve' }));
    expect(opened).toHaveBeenCalledWith('nova serve');
  });

  it('keeps the chosen class in the address and says how many rows it shows', () => {
    render(<CoverageView onOpenForm={() => {}} />);
    fireEvent.click(screen.getByRole('radio', { name: /CLI only/ }));
    const cli = withStatus('cli-only').length;
    expect(new URLSearchParams(window.location.search).get('cov')).toBe('cli');
    expect(screen.getByText(`Showing ${cli} of ${Object.keys(PARITY).length} commands.`)).toBeTruthy();
    // The header row plus one row per CLI-only command.
    expect(screen.getAllByRole('row')).toHaveLength(cli + 1);
  });

  it('reads the class from a shared link', () => {
    window.history.replaceState({}, '', '/?tab=commands&cmdview=coverage&cov=cli');
    render(<CoverageView onOpenForm={() => {}} />);
    expect(screen.getByRole('radio', { name: /CLI only/ }).getAttribute('aria-checked')).toBe('true');
  });

  it('says so when no command matches, and how to see all again', () => {
    render(<CoverageView onOpenForm={() => {}} />);
    fireEvent.change(screen.getByRole('searchbox', { name: 'Filter commands' }), {
      target: { value: 'no-such-command-xyz' },
    });
    expect(screen.getByText(/No command matches/)).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Show all commands' }));
    expect(screen.getAllByRole('row').length).toBe(Object.keys(PARITY).length + 1);
  });
});

/** The Coverage view is a lazy chunk: its import can take seconds on a busy machine. */
const LAZY_VIEW = { timeout: 15_000 };
const LAZY_TEST_MS = 30_000;

describe('the Commands tab', () => {
  it('opens on the forms and offers the Coverage view', async () => {
    window.history.replaceState({}, '', '/?tab=commands&covq=nova%20diff');
    render(<CommandsTab />);
    expect(screen.getByRole('navigation', { name: 'Command list' })).toBeTruthy();
    fireEvent.click(screen.getByRole('tab', { name: 'Coverage' }));
    expect(
      await screen.findByRole('table', { name: 'Where each command lives in the dashboard' }, LAZY_VIEW),
    ).toBeTruthy();
    expect(new URLSearchParams(window.location.search).get('cmdview')).toBe('coverage');
  }, LAZY_TEST_MS);

  it('goes from a Coverage row to the form of that command', async () => {
    const command = withStatus('builder-only')[0]!;
    window.history.replaceState({}, '', `/?tab=commands&cmdview=coverage&covq=${encodeURIComponent(command)}`);
    render(<CommandsTab />);
    const button = await screen.findByRole('button', { name: `Open form for ${command}` }, LAZY_VIEW);
    fireEvent.click(button);
    expect(await screen.findByRole('navigation', { name: 'Command list' }, LAZY_VIEW)).toBeTruthy();
    expect(screen.getByRole('heading', { name: command })).toBeTruthy();
    expect(new URLSearchParams(window.location.search).get('cmdview')).toBeNull();
    expect(new URLSearchParams(window.location.search).get('covq')).toBeNull();
  }, LAZY_TEST_MS);
});
