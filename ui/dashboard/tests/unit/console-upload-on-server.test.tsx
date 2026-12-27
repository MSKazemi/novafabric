/**
 * Run on the server for a command that reads a file you hold. The form offers a file
 * chooser in place of the path: the bytes of the chosen file are sent, never a path,
 * and nothing is sent for a file over its cap or one that holds a private key.
 */
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import type { CapabilityState } from '@/lib/featureGate';

const capability = vi.hoisted(() => ({ state: { state: 'available' } as unknown, asked: [] as string[] }));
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
import { readOperationOf } from '@/components/dashboard/commands/consoleRead';
import { UPLOAD_OPERATIONS } from '@/components/dashboard/commands/consoleUpload';
import { ServeApiError } from '@/lib/api';

const byName = (name: string): CommandDef => COMMANDS.find((c) => c.name === name)!;
const form = (name: string) => render(<CommandBuilder cmd={byName(name)} />);
const runButton = () => screen.queryByRole('button', { name: 'Run on the server' });
const line = () => screen.getByTestId('command-preview').textContent;
const field = (key: string) => document.getElementById(`cmd-field-${key}`) as HTMLInputElement;
const chooser = (key: string) => document.getElementById(`cmd-file-${key}`) as HTMLInputElement;
const type = (key: string, value: string) => fireEvent.change(field(key), { target: { value } });
const choose = (key: string, name: string, content: string) =>
  fireEvent.change(chooser(key), { target: { files: [new File([content], name)] } });
const answer = (result: unknown) => ({ operation: 'x', result, truncated: false, warnings: [] });

async function run() {
  await act(async () => {
    fireEvent.click(runButton()!);
  });
  await waitFor(() => expect(screen.getByRole('heading', { name: 'Result' })).toBeTruthy());
}

beforeEach(() => {
  capability.state = { state: 'available' };
  capability.asked = [];
  consoleRead.mockReset();
  consoleRead.mockResolvedValue(answer({ verdict: 'green' }));
  listRuns.mockReset();
  listRuns.mockResolvedValue({ runs: [{ run_id: '01RUNALPHA' }] });
  vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockReturnValue(560);
});
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe('the table of upload checks', () => {
  const entries = Object.entries(UPLOAD_OPERATIONS);

  it('holds the fourteen checks of the server', () => {
    expect(entries).toHaveLength(14);
  });

  it.each(entries)('%s: every named field is in the form, and the slug is the server\'s', (name, entry) => {
    expect(entry.slug).toBe(readOperationOf(name).slug);
    const keys = byName(name).fields.map((f) => f.key);
    const named = [
      ...Object.values(entry.files),
      ...Object.values(entry.texts ?? {}),
      ...Object.values(entry.params),
      ...Object.keys(entry.sameAsCli),
      ...(entry.notSent ?? []),
    ];
    expect(named.filter((key) => !keys.includes(key))).toEqual([]);
    expect(new Set(named).size).toBe(named.length);
  });

  it.each(entries)('%s: offers Run, labelled experimental, with a chooser for each file', (name, entry) => {
    form(name);
    expect(runButton()).toBeTruthy();
    expect(screen.getByText('experimental')).toBeTruthy();
    for (const key of [...Object.values(entry.files), ...Object.values(entry.texts ?? {})]) {
      expect(chooser(key)?.type, key).toBe('file');
    }
  });

  it('asks the server about the operation of the command', () => {
    form('nova passport verify');
    expect(new Set(capability.asked)).toEqual(new Set(['console_read_passport_verify']));
  });
});

describe('a server that cannot run the check', () => {
  it('shows no file chooser and no Run, and the path is typed as before', () => {
    capability.state = { state: 'not-enabled', flag: null };
    form('nova passport verify');
    expect(runButton()).toBeNull();
    expect(chooser('document')).toBeNull();
    type('document', 'p.json');
    expect(line()).toBe('nova passport verify p.json');
  });
});

describe('what Run sends', () => {
  it('is off until a file is chosen, and says what is missing', () => {
    form('nova passport verify');
    expect(runButton()).toHaveProperty('disabled', true);
    const why = screen.getByTestId('run-needs');
    expect(why.textContent).toContain('document');
    expect(runButton()!.getAttribute('aria-describedby')).toContain(why.id);
    // A typed path is not a file: the browser cannot read it, and the server takes none.
    type('document', '/home/me/p.json');
    expect(runButton()).toHaveProperty('disabled', true);
  });

  it('sends the bytes of the file as base64, and the command line names that file', async () => {
    form('nova passport verify');
    choose('document', 'agent-passport.json', '{"a":1}');
    expect(line()).toBe('nova passport verify agent-passport.json --json');
    expect(field('document').disabled).toBe(true);
    await run();
    expect(consoleRead.mock.calls[0].slice(0, 2)).toEqual(['passport-verify', { document: btoa('{"a":1}') }]);
    expect(screen.getByText('green')).toBeTruthy();
  });

  it('sends bytes that are not text unchanged', async () => {
    form('nova passport verify');
    fireEvent.change(chooser('document'), {
      target: { files: [new File([new Uint8Array([0, 255, 128, 10])], 'b.bin')] },
    });
    await run();
    expect(consoleRead.mock.calls[0][1]).toEqual({ document: 'AP+ACg==' });
  });

  it('a removed file is not sent, and the path can be typed again', () => {
    form('nova passport verify');
    choose('document', 'p.json', '{}');
    fireEvent.click(screen.getByRole('button', { name: 'Remove the file of document' }));
    expect(field('document').disabled).toBe(false);
    expect(field('document').value).toBe('');
    expect(runButton()).toHaveProperty('disabled', true);
  });

  it('a file over its cap is named and not sent', () => {
    form('nova passport verify');
    choose('document', 'big.json', ' '.repeat(64 * 1024 + 1));
    expect(runButton()).toHaveProperty('disabled', true);
    expect(screen.getByTestId('run-needs').textContent).toContain('over 65536 bytes');
    expect(consoleRead).not.toHaveBeenCalled();
  });

  it('files over the total cap together are not sent', () => {
    form('nova replay-equivalence check');
    choose('baseline', 'a.json', ' '.repeat(40 * 1024));
    choose('replay', 'b.json', ' '.repeat(40 * 1024));
    expect(runButton()).toHaveProperty('disabled', true);
    expect(screen.getByTestId('run-needs').textContent).toContain('together over 65536 bytes');
  });

  it('a file that holds a private key never leaves the browser', async () => {
    form('nova evidence runai verify');
    choose('statement', 's.json', '{}');
    choose('workloads', 'w.json', '{}');
    choose('audit', 'a.json', '{}');
    choose('pubkey', 'key.pem', '-----BEGIN PRIVATE KEY-----\nAAAA\n-----END PRIVATE KEY-----\n');
    await run();
    expect(consoleRead).not.toHaveBeenCalled();
    expect(screen.getByText(/holds a private key, so nothing was sent/)).toBeTruthy();
  });

  it('sends a public key as its text, a list as a list, and leaves out what is empty', async () => {
    form('nova eval dataset-version verify');
    choose('chain', 'chain.jsonl', 'x');
    choose('public-key', 'signer.pub', '-----BEGIN PUBLIC KEY-----\nAAAA\n-----END PUBLIC KEY-----\n');
    await run();
    expect(consoleRead.mock.calls[0][1]).toEqual({
      chain: btoa('x'),
      public_key: '-----BEGIN PUBLIC KEY-----\nAAAA\n-----END PUBLIC KEY-----\n',
    });
    cleanup();
    consoleRead.mockClear();

    form('nova replay-equivalence check');
    choose('baseline', 'a.json', '[]');
    choose('replay', 'b.json', '[]');
    type('rule', 'normalize_arguments');
    await run();
    expect(consoleRead.mock.calls[0][1]).toEqual({
      baseline: btoa('[]'),
      replay: btoa('[]'),
      mode: 'ordered',
      tolerance: 0,
      rule: ['normalize_arguments'],
    });
  });

  it('a value the server needs keeps Run off until it is given', () => {
    form('nova insurance coverage check');
    choose('exclusions', 'e.json', '{}');
    choose('facts', 'f.json', '{}');
    expect(runButton()).toHaveProperty('disabled', true);
    expect(screen.getByTestId('run-needs').textContent).toContain('--event-kind');
    type('event-kind', 'erroneous_output');
    // --capsule is a value of the terminal only: Run does not wait for it, Copy does.
    expect(runButton()).toHaveProperty('disabled', false);
    expect(screen.getByRole('button', { name: 'Copy command to clipboard' })).toHaveProperty('disabled', true);
  });

  it('a switch that writes turns Run off and is named', () => {
    form('nova insurance sla verify');
    choose('sla', 'sla.json', '{}');
    type('observed', '99.2');
    expect(runButton()).toHaveProperty('disabled', false);
    fireEvent.click(field('write'));
    expect(runButton()).toHaveProperty('disabled', true);
    expect(screen.getByTestId('run-ignored-options').textContent).toContain('--write');
  });

  it('a run is named by its id, picked like in the other forms', async () => {
    form('nova assure-baseline verify');
    choose('pin', 'pin.json', '{}');
    type('run', '01RUNALPHA');
    await run();
    expect(consoleRead.mock.calls[0].slice(0, 2)).toEqual([
      'assure-baseline-verify',
      { pin: btoa('{}'), run_id: '01RUNALPHA' },
    ]);
  });

  it('a result of an earlier file is said to be so', async () => {
    form('nova passport verify');
    choose('document', 'p.json', '{"a":1}');
    await run();
    expect(screen.queryByTestId('run-stale')).toBeNull();
    choose('document', 'p.json', '{"a":2}');
    expect(screen.getByTestId('run-stale')).toBeTruthy();
  });

  it('a refusal of the server is shown in words that fit a file', async () => {
    consoleRead.mockRejectedValue(new ServeApiError(413, 'passport.verify: a list holds more than 10000 items'));
    form('nova passport verify');
    choose('document', 'p.json', '{}');
    await run();
    expect(screen.getByText('Too large for the server to check.')).toBeTruthy();
    expect(screen.getByText(/more than 10000 items/)).toBeTruthy();
  });
});
