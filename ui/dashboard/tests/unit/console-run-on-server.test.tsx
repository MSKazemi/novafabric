/**
 * The Run button of a command form. Twelve read commands can run on a server started
 * with `nova serve --console-read`. The form offers Run only when the server says it
 * serves that operation, sends only what the operation takes, and never lets a value
 * that the server would ignore pass in silence.
 */
import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import type { CapabilityState } from '@/lib/featureGate';

const capability = vi.hoisted(() => ({
  state: { state: 'available' } as unknown,
  asked: [] as string[],
}));
const consoleRead = vi.hoisted(() => vi.fn());

vi.mock('@/lib/featureGate', async (orig) => ({
  ...(await orig<typeof import('@/lib/featureGate')>()),
  useCapabilityState: (name: string) => {
    capability.asked.push(name);
    return capability.state as CapabilityState;
  },
}));
vi.mock('@/lib/api', async (orig) => {
  const real = await orig<typeof import('@/lib/api')>();
  return { ...real, api: { ...real.api, consoleRead } };
});

import CommandBuilder from '@/components/dashboard/commands/CommandBuilder';
import { COMMANDS, type CommandDef } from '@/components/dashboard/commands/commandRegistry';
import { READ_OPERATIONS } from '@/components/dashboard/commands/consoleRead';
import { ServeApiError } from '@/lib/api';

const byName = (name: string): CommandDef => COMMANDS.find((c) => c.name === name)!;
const form = (name: string) => render(<CommandBuilder cmd={byName(name)} />);
const runButton = () => screen.queryByRole('button', { name: 'Run on the server' });
const field = (key: string) => document.getElementById(`cmd-field-${key}`) as HTMLInputElement;
const type = (key: string, value: string) => fireEvent.change(field(key), { target: { value } });

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

const answer = (result: unknown) => ({ operation: 'x', result, truncated: false, warnings: [] });

beforeEach(() => {
  capability.state = { state: 'available' };
  capability.asked = [];
  consoleRead.mockReset();
});
afterEach(cleanup);

describe('which forms offer Run', () => {
  it('a command the server cannot run has no Run button and stays copy only', () => {
    form('nova diff');
    expect(runButton()).toBeNull();
    expect(screen.getByText('Copy only')).toBeTruthy();
    // It asks about no capability at all.
    expect(capability.asked).toEqual([]);
  });

  it('a read command asks the server about its own operation, by the name the server uses', () => {
    form('nova label get');
    expect(runButton()).toBeTruthy();
    expect(new Set(capability.asked)).toEqual(new Set(['console_read_label_get']));
  });

  it.each(Object.keys(READ_OPERATIONS))('%s offers Run when the server serves it', (name) => {
    form(name);
    expect(runButton()).toBeTruthy();
  });

  it('a server started without the option offers no Run, and the form says how to get it', () => {
    capability.state = { state: 'not-enabled', flag: null };
    form('nova label get');
    expect(runButton()).toBeNull();
    const note = screen.getByTestId('run-unavailable');
    expect(note.textContent).toContain('nova serve --experimental --console-read');
    expect(screen.getByText('Copy only')).toBeTruthy();
  });

  it('an older server that does not know the operation offers no Run either', () => {
    capability.state = { state: 'not-served', serverVersion: '0.123.0', dashboardVersion: '0.125.0' };
    form('nova label get');
    expect(runButton()).toBeNull();
    expect(screen.getByTestId('run-unavailable')).toBeTruthy();
  });

  it.each([{ state: 'pending' }, { state: 'unknown' }])(
    'while the server has not answered ($state) the form shows no Run and no claim about it',
    (state) => {
      capability.state = state;
      form('nova label get');
      expect(runButton()).toBeNull();
      expect(screen.queryByTestId('run-unavailable')).toBeNull();
    },
  );
});

describe('what Run sends', () => {
  it('is off until the required values are there, for the same reason as Copy', () => {
    form('nova label get');
    const run = runButton()!;
    expect(run).toHaveProperty('disabled', true);
    const blocked = screen.getByTestId('copy-blocked');
    expect(run.getAttribute('aria-describedby')).toBe(blocked.id);
    type('asset', 'model:demo');
    type('label', 'prod');
    expect(runButton()).toHaveProperty('disabled', false);
  });

  it('sends the values under the names of the operation, and nothing else', async () => {
    consoleRead.mockResolvedValue(answer({ asset: 'model:demo', label: 'prod', version: '1.2.0' }));
    form('nova label get');
    type('asset', 'model:demo');
    type('label', 'prod');
    // `--json` is a switch of the terminal; the server always answers the JSON result.
    fireEvent.click(field('json'));
    await act(async () => {
      fireEvent.click(runButton()!);
    });
    expect(consoleRead).toHaveBeenCalledTimes(1);
    const [slug, params, signal] = consoleRead.mock.calls[0];
    expect(slug).toBe('label-get');
    expect(params).toEqual({ asset: 'model:demo', label: 'prod' });
    expect(signal).toBeInstanceOf(AbortSignal);
    expect(await screen.findByRole('heading', { name: 'Result' })).toBeTruthy();
    expect(screen.getByText('1.2.0')).toBeTruthy();
  });

  it('sends a switch under the server name, which is not the name of the flag', async () => {
    consoleRead.mockResolvedValue(answer([]));
    form('nova eval score config list');
    fireEvent.click(field('all'));
    await act(async () => {
      fireEvent.click(runButton()!);
    });
    expect(consoleRead.mock.calls[0].slice(0, 2)).toEqual(['eval-score-config-list', { all_versions: true }]);
  });

  it('a value the server would not use turns Run off and names the option, so nothing is ignored in silence', () => {
    form('nova pricing show');
    type('model-id', 'gpt-4o');
    expect(runButton()).toHaveProperty('disabled', false);
    type('pricing-catalog', '/etc/nova/prices.yaml');
    const run = runButton()!;
    expect(run).toHaveProperty('disabled', true);
    const note = screen.getByTestId('run-ignored-options');
    expect(note.textContent).toContain('--pricing-catalog');
    expect(run.getAttribute('aria-describedby')).toContain(note.id);
    // Copy still works: the terminal can use the option.
    expect(screen.getByRole('button', { name: 'Copy command to clipboard' })).toHaveProperty('disabled', false);
    type('pricing-catalog', '');
    expect(runButton()).toHaveProperty('disabled', false);
    expect(screen.queryByTestId('run-ignored-options')).toBeNull();
  });

  it('a switch that would change something on the server turns Run off too', () => {
    form('nova session list');
    expect(runButton()).toHaveProperty('disabled', false);
    fireEvent.click(field('rebuild-index'));
    expect(runButton()).toHaveProperty('disabled', true);
    expect(screen.getByTestId('run-ignored-options').textContent).toContain('--rebuild-index');
  });

  it('a default value that the server does not take is not a reason to refuse', () => {
    // `nova prompt diff` has --unified 3 and --output-format unified as defaults.
    form('nova prompt diff');
    type('ref-a', 'greet@1');
    type('ref-b', 'greet@2');
    expect(runButton()).toHaveProperty('disabled', false);
    expect(screen.queryByTestId('run-ignored-options')).toBeNull();
  });

  it('names the terminal command that prints the same result, written by the form itself', () => {
    form('nova label get');
    type('asset', 'model:demo');
    type('label', 'my label');
    const same = screen.getByTestId('run-same-as');
    expect(same.textContent).toBe("nova label get model:demo 'my label' --json");
  });

  it('for a command whose JSON is an output format, the terminal command says that format', () => {
    form('nova prompt diff');
    type('ref-a', 'greet@1');
    type('ref-b', 'greet@2');
    expect(screen.getByTestId('run-same-as').textContent).toBe(
      'nova prompt diff greet@1 greet@2 --unified 3 --output-format json',
    );
  });
});

describe('a run and its result', () => {
  it('says that it is running, and Cancel stops the request and shows no result', async () => {
    const pending = deferred<never>();
    consoleRead.mockReturnValue(pending.promise);
    form('nova view list');
    await act(async () => {
      fireEvent.click(runButton()!);
    });
    expect(screen.getByRole('status').textContent).toContain('Running nova view list on the server');
    // No second run while one is going.
    expect(runButton()).toHaveProperty('disabled', true);
    const signal = consoleRead.mock.calls[0][2] as AbortSignal;
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    });
    expect(signal.aborted).toBe(true);
    expect(screen.getByText('Cancelled. Nothing is shown.')).toBeTruthy();
    expect(runButton()).toHaveProperty('disabled', false);
  });

  it('drops the answer of a cancelled run that arrives late, and shows the newer one', async () => {
    const first = deferred<ReturnType<typeof answer>>();
    const second = deferred<ReturnType<typeof answer>>();
    consoleRead.mockReturnValueOnce(first.promise).mockReturnValueOnce(second.promise);
    form('nova view list');
    await act(async () => {
      fireEvent.click(runButton()!);
    });
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    });
    await act(async () => {
      fireEvent.click(runButton()!);
    });
    await act(async () => {
      first.resolve(answer([{ name: 'old-view' }]));
    });
    expect(screen.queryByText('old-view')).toBeNull();
    expect(screen.getByRole('status').textContent).toContain('Running');
    await act(async () => {
      second.resolve(answer([{ name: 'new-view' }]));
    });
    expect(screen.getByText('new-view')).toBeTruthy();
    expect(screen.queryByText('old-view')).toBeNull();
  });

  it('a refusal is shown as a refusal with the reason of the server, never as an empty result', async () => {
    consoleRead.mockRejectedValue(new ServeApiError(422, 'asset: not a valid asset name'));
    form('nova label list');
    type('asset', 'model:demo');
    await act(async () => {
      fireEvent.click(runButton()!);
    });
    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toContain('asset: not a valid asset name');
    expect(screen.queryByText(/found nothing/)).toBeNull();
  });

  it('says so when the form changed after the run, because the result is of the earlier values', async () => {
    consoleRead.mockResolvedValue(answer([{ label: 'prod' }]));
    form('nova label list');
    type('asset', 'model:demo');
    await act(async () => {
      fireEvent.click(runButton()!);
    });
    expect(await screen.findByText('prod')).toBeTruthy();
    expect(screen.queryByTestId('run-stale')).toBeNull();
    type('asset', 'model:other');
    expect(screen.getByTestId('run-stale').textContent).toContain('model:demo');
    // Back to the values of the run: the note goes.
    type('asset', 'model:demo');
    expect(screen.queryByTestId('run-stale')).toBeNull();
  });

  it('stops a request that is still going when the form is closed', async () => {
    const pending = deferred<never>();
    consoleRead.mockReturnValue(pending.promise);
    const view = form('nova view list');
    await act(async () => {
      fireEvent.click(runButton()!);
    });
    const signal = consoleRead.mock.calls[0][2] as AbortSignal;
    view.unmount();
    expect(signal.aborted).toBe(true);
  });

  it('tells a person that Run only reads, in place of the copy-only note', () => {
    form('nova label get');
    expect(screen.queryByText('Copy only')).toBeNull();
    const note = screen.getByTestId('run-note');
    expect(within(note).getByText('Run reads only')).toBeTruthy();
  });
});
