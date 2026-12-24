/**
 * The connect screen's three ways in: connect, look at labelled synthetic runs, or copy a
 * capture command. The last two work with no server, send nothing and never see the token.
 * Every command comes from the generated CLI registry.
 */
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('@/lib/api', () => ({
  ping: vi.fn(), validateToken: vi.fn(), setConnection: vi.fn(),
  getConnection: () => ({ token: null, base: '' }),
  api: {},
}));

import ConnectPanel from '@/components/dashboard/ConnectPanel';
import { nextStepCommands, readOnlyLinkCommand, registryCommand } from '@/components/dashboard/onboarding/registryCommand';
import connectPanelSource from '@/components/dashboard/ConnectPanel.tsx?raw';
import { splitCommandLine } from '@/lib/shell';

const TOKEN = 'connect-routes-secret-5d1e';

describe('commands from the CLI registry', () => {
  it('builds the next steps with run ids to replace', () => {
    expect(nextStepCommands(null)).toEqual({
      inspect: 'nova replay RUN_ID --mode forensic',
      compare: 'nova diff RUN_A RUN_B',
      verify: 'nova verify RUN_ID',
    });
    expect(readOnlyLinkCommand()).toBe('nova serve --new-link --scope read');
  });

  it("uses the server's own capsule directory, quoted as one argument", () => {
    const { inspect, compare, verify } = nextStepCommands("/data/my agent's runs/");
    for (const [line, argv] of [
      [inspect, ['nova', 'replay', "/data/my agent's runs/RUN_ID", '--mode', 'forensic']],
      [compare, ['nova', 'diff', "/data/my agent's runs/RUN_A", "/data/my agent's runs/RUN_B"]],
      [verify, ['nova', 'verify', "/data/my agent's runs/RUN_ID"]],
    ] as const) {
      expect(splitCommandLine(line)).toEqual({ ok: true, argv });
    }
  });

  it('refuses what the CLI does not have', () => {
    expect(() => registryCommand('nova demo')).toThrow(/no nova demo/);
    expect(() => registryCommand('nova verify', { 'capsule-dir': 'x', nope: 'y' })).toThrow(/no nope/);
    expect(() => registryCommand('nova replay', { capsule: 'x', mode: 'rerun' })).toThrow(/does not accept/);
    expect(() => registryCommand('nova verify')).toThrow(/needs capsule-dir/);
  });

  it('names only real nova serve options in the text of the form', () => {
    // This text is in the first page load, which must not carry the whole registry.
    const lines = [...connectPanelSource.matchAll(/>nova serve((?: --[a-z-]+)+)</g)].map((m) => m[1].trim().split(' '));
    expect(lines).toEqual([['--experimental'], ['--new-link']]);
    for (const flags of lines) {
      expect(() => registryCommand('nova serve', Object.fromEntries(flags.map((f) => [f.slice(2), 'true'])))).not.toThrow();
    }
  });
});

describe('ConnectPanel routes', () => {
  const writeText = vi.fn();
  const fetchSpy = vi.fn(async () => { throw new Error('these routes must not call the server'); });

  beforeEach(() => {
    writeText.mockReset().mockResolvedValue(undefined);
    fetchSpy.mockClear();
    vi.stubGlobal('fetch', fetchSpy);
    Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true });
  });
  afterEach(() => vi.unstubAllGlobals());

  function open() {
    render(<ConnectPanel bootError={null} setBootError={vi.fn()} onConnected={vi.fn()} />);
    fireEvent.change(screen.getByLabelText('Session token'), { target: { value: TOKEN } });
  }

  it('opens the labelled sample mode, and returns to the form as it was', async () => {
    open();
    fireEvent.click(screen.getByRole('button', { name: 'Explore sample data' }));
    expect(await screen.findByRole('region', { name: 'Sample mode: synthetic data, not your runs' })).toBeTruthy();
    expect(screen.getAllByRole('heading', { level: 1 })).toHaveLength(1);
    expect(screen.queryByLabelText('Session token')).toBeNull();

    fireEvent.click(screen.getByRole('button', { name: 'Leave sample mode' }));
    expect((screen.getByLabelText('Session token') as HTMLInputElement).value).toBe(TOKEN);
    await waitFor(() => expect(document.activeElement).toBe(screen.getByRole('button', { name: 'Explore sample data' })));
    expect(fetchSpy).not.toHaveBeenCalled();
  });

  it('shows and copies the capture command and the next steps, without the token', async () => {
    open();
    const toggle = screen.getByRole('button', { name: 'Capture a run' });
    expect(toggle.getAttribute('aria-expanded')).toBe('false');
    fireEvent.click(toggle);
    const guide = await screen.findByRole('region', { name: 'Capture a run on this computer' });
    expect(toggle.getAttribute('aria-expanded')).toBe('true');

    const expected = [
      'nova capture -- python agent.py',
      'nova replay RUN_ID --mode forensic',
      'nova diff RUN_A RUN_B',
      'nova verify RUN_ID',
      'nova serve --new-link --scope read',
    ];
    for (const command of expected) fireEvent.click(within(guide).getByRole('button', { name: `Copy ${command}` }));
    await waitFor(() => expect(writeText.mock.calls.map(([text]) => text)).toEqual(expected));
    expect(guide.textContent).not.toContain(TOKEN);
    expect(fetchSpy).not.toHaveBeenCalled();

    fireEvent.click(toggle);
    await waitFor(() => expect(screen.queryByTestId('connect-guide')).toBeNull());
  });

  it('says what each step may do', async () => {
    open();
    fireEvent.click(screen.getByRole('button', { name: 'Capture a run' }));
    const guide = await screen.findByTestId('connect-guide');
    expect(guide.textContent).toMatch(/needs no server, token or administrator account/);
    expect(guide.textContent).toMatch(/Looking needs only the read scope/);
    expect(guide.textContent).toMatch(/an unsealed capsule has no seal to verify/);
  });
});

describe('ConnectPanel when a route cannot be loaded', () => {
  afterEach(() => {
    vi.doUnmock('@/components/dashboard/onboarding/ConnectGuide');
    vi.resetModules();
  });

  it('keeps the form and says so', async () => {
    vi.resetModules();
    vi.doMock('@/components/dashboard/onboarding/ConnectGuide', () => { throw new Error('gone'); });
    const Panel = (await import('@/components/dashboard/ConnectPanel')).default;
    render(<Panel bootError={null} setBootError={vi.fn()} onConnected={vi.fn()} />);
    fireEvent.click(screen.getByRole('button', { name: 'Capture a run' }));
    expect(await screen.findByText(/could not be loaded/)).toBeTruthy();
    expect(screen.getByLabelText('Session token')).toBeTruthy();
  });
});
