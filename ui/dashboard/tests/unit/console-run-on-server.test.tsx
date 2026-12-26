/**
 * The Run button of a command form. Some read commands can run on a server started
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
const listRuns = vi.hoisted(() => vi.fn());

vi.mock('@/lib/featureGate', async (orig) => ({
  ...(await orig<typeof import('@/lib/featureGate')>()),
  useCapabilityState: (name: string) => {
    capability.asked.push(name);
    return capability.state as CapabilityState;
  },
}));
vi.mock('@/lib/api', async (orig) => {
  const real = await orig<typeof import('@/lib/api')>();
  return { ...real, api: { ...real.api, consoleRead, listRuns } };
});

import CommandBuilder from '@/components/dashboard/commands/CommandBuilder';
import { COMMANDS, type CommandDef } from '@/components/dashboard/commands/commandRegistry';
import { READ_OPERATIONS } from '@/components/dashboard/commands/consoleRead';
import { ServeApiError } from '@/lib/api';

const byName = (name: string): CommandDef => COMMANDS.find((c) => c.name === name)!;
const form = (name: string) => render(<CommandBuilder cmd={byName(name)} />);
const runButton = () => screen.queryByRole('button', { name: 'Run on the server' });
const line = () => screen.getByTestId('command-preview').textContent;
const CANNOT = 'This server cannot run this command. Copy it and run it in a terminal.';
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
  listRuns.mockReset();
  listRuns.mockResolvedValue({ runs: [{ run_id: '01RUNALPHA' }, { run_id: '01RUNBRAVO' }] });
  // The result table is the shared virtual DataTable: jsdom has no layout.
  vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockReturnValue(560);
});
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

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

  it.each([
    ['a server started without the option', { state: 'not-enabled', flag: null }],
    ['an older server', { state: 'not-served', serverVersion: '0.122.0', dashboardVersion: '0.125.0' }],
    ['a server whose capability list cannot be read', { state: 'unknown' }],
  ])('%s: no Run, the line that says so, and the form as it was', (_name, state) => {
    capability.state = state;
    form('nova label get');
    expect(runButton()).toBeNull();
    expect(screen.getByTestId('run-unavailable').textContent).toContain(CANNOT);
    expect(screen.getByText('Copy only')).toBeTruthy();
    // The line is the plain one of the form: nothing here prints a JSON result for the user.
    type('asset', 'model:demo');
    type('label', 'prod');
    expect(line()).toBe('nova label get model:demo prod');
    expect(field('json').disabled).toBe(false);
  });

  it('names the option that turns Run on, only to a server that has it', () => {
    capability.state = { state: 'not-enabled', flag: null };
    form('nova label get');
    expect(screen.getByTestId('run-unavailable').textContent).toContain('nova serve --experimental --console-read');
    cleanup();
    capability.state = { state: 'not-served', serverVersion: '0.122.0', dashboardVersion: '0.125.0' };
    form('nova label get');
    expect(screen.getByTestId('run-unavailable').textContent).not.toContain('--console-read');
  });

  it('while the server has not answered the form shows no Run and no claim about it', () => {
    capability.state = { state: 'pending' };
    form('nova label get');
    expect(runButton()).toBeNull();
    expect(screen.queryByTestId('run-unavailable')).toBeNull();
  });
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

  it('the one command line is the line that prints the same result, and Copy copies it', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true });
    form('nova label get');
    type('asset', 'model:demo');
    type('label', 'my label');
    expect(line()).toBe("nova label get model:demo 'my label' --json");
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Copy command to clipboard' }));
    });
    expect(writeText).toHaveBeenCalledWith("nova label get model:demo 'my label' --json");
    // The switch that the line holds is shown as on, and cannot be taken out of it.
    expect(field('json').checked).toBe(true);
    expect(field('json').disabled).toBe(true);
  });

  it('for a command whose JSON is an output format, the line and the field say that format', () => {
    form('nova prompt diff');
    type('ref-a', 'greet@1');
    type('ref-b', 'greet@2');
    expect(line()).toBe('nova prompt diff greet@1 greet@2 --unified 3 --output-format json');
    expect(field('output-format').value).toBe('json');
    expect(field('output-format').disabled).toBe(true);
  });
});

describe('a parameter that is a run id', () => {
  // Their run is an argument, not an option.
  const RUN_AS_ARGUMENT: Record<string, string> = {
    'nova aibom validate': 'nova aibom validate 01RUNBRAVO --json',
    'nova energy verify': 'nova energy verify 01RUNBRAVO --json',
    'nova ledger status': 'nova ledger status 01RUNBRAVO --format json',
    'nova ledger verify': 'nova ledger verify 01RUNBRAVO --json',
    'nova media list': 'nova media list 01RUNBRAVO --json',
    'nova pii status': 'nova pii status 01RUNBRAVO --json',
  };
  const RUN_COMMANDS = Object.entries(READ_OPERATIONS)
    .filter(([, op]) => 'run_id' in op.params)
    .map(([name, op]) => [name, op.params.run_id!] as const);

  it('is taken by the verify commands of a run', () => {
    expect(RUN_COMMANDS.map(([name]) => name)).toEqual([
      'nova aibom validate',
      'nova capture-ui show',
      'nova capture-ui verify',
      'nova media list',
      'nova memory trace',
      'nova provenance show',
      'nova provenance verify',
      'nova provenance watermark show',
      'nova comment list',
      'nova consent verify',
      'nova embodied odd show',
      'nova embodied sim2real show',
      'nova embodied sim2real verify',
      'nova embodied teleop list',
      'nova embodied timing show',
      'nova embodied trajectory verify',
      'nova eval score list',
      'nova hitl context verify',
      'nova ledger status',
      'nova model chain verify',
      'nova pii status',
      'nova preservation ltv verify',
      'nova preservation reseal verify',
      'nova safety control show',
      'nova safety signal list',
      'nova safety tripwire list',
      'nova science instrument show',
      'nova science lab show',
      'nova science lab verify',
      'nova science receipt verify',
      'nova energy verify',
      'nova ledger verify',
    ]);
  });

  // `comment list` needs a subject too and `memory trace` a key: each has its own test below.
  const RUN_ID_ALONE = RUN_COMMANDS.filter(([name]) => !['nova comment list', 'nova memory trace'].includes(name));

  it.each(RUN_ID_ALONE)('%s offers the run ids the server lists, and sends the one picked', async (name, key) => {
    consoleRead.mockResolvedValue(answer({ status: 'empty', verdicts: [], defects: [] }));
    await act(async () => {
      form(name);
    });
    expect(listRuns).toHaveBeenCalledTimes(1);
    fireEvent.focus(field(key));
    fireEvent.click(screen.getByRole('button', { name: '01RUNBRAVO' }));
    expect(field(key).value).toBe('01RUNBRAVO');
    expect(line()).toBe(RUN_AS_ARGUMENT[name] ?? `${name} --capsule 01RUNBRAVO --json`);
    await act(async () => {
      fireEvent.click(runButton()!);
    });
    expect(consoleRead.mock.calls[0][1]).toEqual({ run_id: '01RUNBRAVO' });
  });

  it('comment list sends a subject, with the run id only when it is filled', async () => {
    consoleRead.mockResolvedValue(answer([]));
    await act(async () => {
      form('nova comment list');
    });
    expect(screen.getByTestId('run-operation-note').textContent).toContain('--subject takes a run id');
    expect(runButton()).toHaveProperty('disabled', true);
    type('subject', '01RUNBRAVO');
    await act(async () => {
      fireEvent.click(runButton()!);
    });
    expect(consoleRead.mock.calls[0]).toEqual(['comment-list', { subject: '01RUNBRAVO' }, expect.anything()]);
  });

  it('memory trace sends the run and the key', async () => {
    consoleRead.mockResolvedValue(answer({ key: 'prefs', writers: [], readers: [] }));
    await act(async () => {
      form('nova memory trace');
    });
    type('capsule', '01RUNBRAVO');
    expect(runButton()).toHaveProperty('disabled', true);
    type('key', 'prefs');
    expect(line()).toBe('nova memory trace 01RUNBRAVO --key prefs --output json');
    await act(async () => {
      fireEvent.click(runButton()!);
    });
    expect(consoleRead.mock.calls[0][1]).toEqual({ run_id: '01RUNBRAVO', key: 'prefs' });
  });

  it('takes a typed id that the list does not hold', async () => {
    await act(async () => {
      form('nova consent verify');
    });
    type('capsule', '01OLDERRUN');
    expect(line()).toBe('nova consent verify --capsule 01OLDERRUN --json');
    expect(runButton()).toHaveProperty('disabled', false);
  });

  it('says that the list could not be read, not that there are no runs, and the field still works', async () => {
    listRuns.mockRejectedValue(new ServeApiError(500, 'index unreadable'));
    await act(async () => {
      form('nova consent verify');
    });
    expect(screen.getByTestId('load-failed').textContent).toContain('you can still type a value');
    type('capsule', '01OLDERRUN');
    expect(runButton()).toHaveProperty('disabled', false);
  });

  it('a server that cannot run the command is not asked for runs', async () => {
    capability.state = { state: 'not-enabled', flag: null };
    await act(async () => {
      form('nova consent verify');
    });
    expect(listRuns).not.toHaveBeenCalled();
    expect(field('capsule').getAttribute('type')).toBe('text');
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
