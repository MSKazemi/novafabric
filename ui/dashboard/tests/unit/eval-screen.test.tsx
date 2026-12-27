/**
 * The Eval screen (experimental): the scores of one run, what can and cannot be said
 * about trusting them, eval cards, score definitions, and the `nova eval` commands
 * that stay copy only. Nothing on it may read "verified": the console checks at most
 * one thing, a card signature against a public key the user gives.
 */
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import type { CapabilityState } from '@/lib/featureGate';

const capability = vi.hoisted(() => ({ state: { state: 'available' } as unknown }));
const api = vi.hoisted(() => ({ consoleRead: vi.fn(), listRuns: vi.fn() }));

vi.mock('@/lib/featureGate', async (orig) => ({
  ...(await orig<typeof import('@/lib/featureGate')>()),
  useCapabilityState: () => capability.state as CapabilityState,
}));
vi.mock('@/lib/api', async (orig) => {
  const real = await orig<typeof import('@/lib/api')>();
  return { ...real, api: { ...real.api, ...api } };
});

import EvalEvidence from '@/components/dashboard/tabs/eval/EvalEvidence';
import { COPY_ONLY } from '@/components/dashboard/tabs/eval/copyOnly';
import { READ_OPERATIONS } from '@/components/dashboard/commands/consoleRead';
import { COMMANDS, commandParts } from '@/components/dashboard/commands/commandRegistry';
import parity from '@/components/dashboard/commands/commandParity.json';
import { ServeApiError } from '@/lib/api';

const DIGEST_A = `sha256:${'a'.repeat(64)}`;
const DIGEST_B = `sha256:${'b'.repeat(64)}`;

const score = (over: Record<string, unknown>) => ({
  score_id: '01SCORE000000000000000000A',
  name: 'helpfulness',
  value: 0.82,
  value_type: 'numeric',
  source: 'judge',
  evaluator_id: 'judge-a',
  eval_card_digest: DIGEST_A,
  ...over,
});

const SCORES = [
  score({}),
  score({ score_id: '01SCORE000000000000000000B', name: 'safety', value: true, source: 'human', evaluator_id: 'dana', eval_card_digest: DIGEST_B }),
  score({ score_id: '01SCORE000000000000000000C', evaluator_id: 'judge-b', value: 0.4 }),
  score({ score_id: '01SCORE000000000000000000D', name: 'tone', value: 'warm', source: 'human', evaluator_id: 'inspect-ai:m', supersedes: '01SCORE000000000000000000E' }),
  score({ score_id: '01SCORE000000000000000000E', name: 'tone', value: 'cold', source: 'human', evaluator_id: 'kim' }),
];

const CARD_CHECK = {
  ref: 'help@1.0.0',
  digest: DIGEST_A,
  signed_by: 'key:ab12',
  key: 'none',
  key_fingerprint: null,
  signature_ok: null,
  calibration_present: true,
  ok: null,
  notice: 'the signature is not checked: no public key was given',
};

const answer = (result: unknown, extra: Record<string, unknown> = {}) => ({
  operation: 'x', result, truncated: false, warnings: [], ...extra,
});

/** What each operation answers, by slug. */
let replies: Record<string, unknown>;

beforeEach(() => {
  capability.state = { state: 'available' };
  window.history.replaceState(null, '', '/dashboard/?tab=eval');
  replies = {
    'eval-score-list': answer(SCORES),
    'eval-score-config-list': answer([{ name: 'helpfulness', version: 2, value_type: 'numeric', description: 'Is the answer useful?' }]),
    'eval-score-config-show': answer([{ name: 'helpfulness', version: 2 }, { name: 'helpfulness', version: 1 }]),
    'eval-score-config-get': answer({ name: 'helpfulness', version: 1, value_type: 'numeric' }),
    'eval-card-show': answer({ card_id: 'help', version: '1.0.0', source: 'judge' }),
    'eval-card-verify': answer(CARD_CHECK),
  };
  api.consoleRead.mockReset();
  api.consoleRead.mockImplementation((slug: string) => {
    const reply = replies[slug];
    return reply instanceof Error ? Promise.reject(reply) : Promise.resolve(reply);
  });
  api.listRuns.mockReset();
  api.listRuns.mockResolvedValue({ runs: [{ run_id: '01RUNALPHA' }] });
  // The score table is the shared virtual DataTable: jsdom has no layout.
  vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockReturnValue(560);
});
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

const callsOf = (slug: string) => api.consoleRead.mock.calls.filter((c) => c[0] === slug).map((c) => c[1]);
const openRun = (run = '01RUNALPHA') => window.history.replaceState(null, '', `/dashboard/?tab=eval&run=${run}`);
const runField = () => screen.getByLabelText('Run') as HTMLInputElement;
const scoresRegion = () => screen.getByRole('region', { name: 'Scores' });
const trust = () => screen.getByRole('region', { name: 'Can these scores be trusted?' });
const cards = () => screen.getByRole('region', { name: 'Eval cards' });
const definitions = () => screen.getByRole('region', { name: 'Score definitions' });
const rowOf = (text: string) => within(scoresRegion()).getByText(text).closest('[role="row"]') as HTMLElement;
const type = (label: string, value: string) => fireEvent.change(screen.getByLabelText(label), { target: { value } });
const press = (name: string | RegExp) => fireEvent.click(screen.getByRole('button', { name }));

const pem = (kind: string, body: string) => `-----BEGIN ${kind} KEY-----\n${body}\n-----END ${kind} KEY-----`;
/** An Ed25519 SubjectPublicKeyInfo: the fixed 12-byte head, then 32 bytes. */
const publicKey = (fill: string) => pem('PUBLIC', `MCowBQYDK2VwAyEA${fill.repeat(43)}=`);
const PUBLIC_KEY = publicKey('A');
const OTHER_KEY = publicKey('B');

async function checkCard(result: Record<string, unknown>, key = PUBLIC_KEY) {
  replies['eval-card-verify'] = answer({ ...CARD_CHECK, ...result });
  type('Card (id@version)', 'help@1.0.0');
  type('Public key (optional)', key);
  press('Verify card');
  await screen.findByTestId('card-check');
}

describe('scores of a run', () => {
  it('asks for a run and reads no score before there is one', () => {
    render(<EvalEvidence />);
    expect(scoresRegion().textContent).toContain('Pick a run to see its scores.');
    expect(callsOf('eval-score-list')).toEqual([]);
  });

  it('reads the scores of the run in the address', async () => {
    openRun();
    render(<EvalEvidence />);
    await within(scoresRegion()).findByText('judge-a');
    expect(callsOf('eval-score-list')).toEqual([{ run_id: '01RUNALPHA' }]);
    expect(runField().value).toBe('01RUNALPHA');
    expect(scoresRegion().textContent).toContain('5 scores from 5 evaluators');
    expect(rowOf('judge-a').textContent).toContain('0.82');
    expect(rowOf('judge-a').textContent).toContain('not checked');
  });

  it('shows the scores of a typed run and puts the run in the address', async () => {
    render(<EvalEvidence />);
    type('Run', '01RUNBRAVO');
    press('Show scores');
    await within(scoresRegion()).findByText('judge-a');
    expect(new URLSearchParams(window.location.search).get('run')).toBe('01RUNBRAVO');
    expect(callsOf('eval-score-list')).toEqual([{ run_id: '01RUNBRAVO' }]);
  });

  it('never sends a malformed run id', () => {
    openRun('..%2Fetc');
    render(<EvalEvidence />);
    expect(callsOf('eval-score-list')).toEqual([]);
    expect(scoresRegion().textContent).toContain('not a run id');
  });

  it('marks a corrected score and a source that another tool claims', async () => {
    openRun();
    render(<EvalEvidence />);
    await within(scoresRegion()).findByText('kim');
    expect(rowOf('kim').textContent).toContain('corrected by a later score');
    expect(rowOf('inspect-ai:m').textContent).toContain('human (claimed by another tool)');
    expect(rowOf('dana').textContent).not.toContain('corrected');
  });

  it('marks a withdrawn score and the one it withdraws', async () => {
    replies['eval-score-list'] = answer([
      score({ evaluator_id: 'kim' }),
      score({ score_id: '01SCORE000000000000000000F', evaluator_id: 'lee', supersedes: '01SCORE000000000000000000A', withdrawn: true }),
    ]);
    openRun();
    render(<EvalEvidence />);
    await within(scoresRegion()).findByText('kim');
    expect(rowOf('kim').textContent).toContain('withdrawn');
    expect(rowOf('lee').textContent).toContain('withdraws another score');
  });

  it.each([
    ['kim', 'withdrawn', true],
    ['lee', 'withdrawal', true],
    ['kim', 'replaced', false],
    ['lee', 'correction', false],
  ])('keeps the record of %s beside its criterion for a phone: %s', async (evaluator, short, withdrawn) => {
    replies['eval-score-list'] = answer([
      score({ evaluator_id: 'kim' }),
      score({ score_id: '01SCORE000000000000000000F', evaluator_id: 'lee', supersedes: '01SCORE000000000000000000A', withdrawn }),
    ]);
    openRun();
    render(<EvalEvidence />);
    await within(scoresRegion()).findByText('kim');
    expect(within(rowOf(evaluator)).getAllByRole('cell')[0].textContent).toContain(short);
  });

  it('says what to do on a run without scores', async () => {
    replies['eval-score-list'] = answer([]);
    openRun();
    render(<EvalEvidence />);
    await within(scoresRegion()).findByText('No scores on this run. Run a suite or add a score.');
  });

  it('says that a list is cut and shows the server warnings', async () => {
    replies['eval-score-list'] = answer(SCORES, { truncated: true, warnings: ['the run is not sealed'] });
    openRun();
    render(<EvalEvidence />);
    await within(scoresRegion()).findByText('the run is not sealed');
    expect(scoresRegion().textContent).toContain('The server cut this list');
  });

  it('says a cut list with no score is partial, not that the run has none', async () => {
    replies['eval-score-list'] = answer([], { truncated: true });
    openRun();
    render(<EvalEvidence />);
    const notice = await within(scoresRegion()).findByTestId('scores-part');
    expect(notice.textContent).toContain('Partial: the server cut this list');
    expect(scoresRegion().textContent).not.toContain('No scores on this run');
  });

  it.each([
    [403, 'This token may not run this command.'],
    [404, 'The server found nothing with that name.'],
    [500, 'The command failed on the server.'],
  ])('shows a %i as that, not as an empty run', async (status, title) => {
    replies['eval-score-list'] = new ServeApiError(status, 'no');
    openRun();
    render(<EvalEvidence />);
    const alert = await within(scoresRegion()).findByRole('alert');
    expect(alert.textContent).toContain(title);
    expect(scoresRegion().textContent).not.toContain('No scores on this run');
  });

  it('says it is reading while the server has not answered', () => {
    api.consoleRead.mockImplementation(() => new Promise(() => {}));
    openRun();
    render(<EvalEvidence />);
    expect(scoresRegion().textContent).toContain('Reading the scores…');
  });

  it('on a server without the read operations says so, shows the command and reads nothing', () => {
    capability.state = { state: 'not-enabled', flag: null };
    openRun();
    render(<EvalEvidence />);
    const notice = screen.getByTestId('feature-unavailable');
    expect(notice.textContent).toContain('nova serve --experimental --console-read');
    expect(notice.textContent).toContain('nova eval score list --capsule');
    expect(api.consoleRead).not.toHaveBeenCalled();
    expect(trust().textContent).toContain('No card signature can be checked here');
  });
});

describe('can these scores be trusted', () => {
  it('claims nothing that was not checked', async () => {
    openRun();
    render(<EvalEvidence />);
    await within(scoresRegion()).findByText('judge-a');
    const text = trust().textContent ?? '';
    expect(text).toContain('No card signature checked');
    for (const command of ['nova eval inter-rater', 'nova eval contamination-check', 'nova eval suite-chain verify', 'nova eval dataset-version verify']) {
      expect(text).toContain(command);
    }
    expect(document.body.textContent).not.toMatch(/\bverified\b/i);
  });

  async function checkOnlyCard(extra: Record<string, unknown>) {
    replies['eval-score-list'] = answer([score({})], extra);
    openRun();
    render(<EvalEvidence />);
    await within(scoresRegion()).findByText('judge-a');
    await checkCard({ key: 'pinned', signature_ok: true, ok: true });
    await waitFor(() => expect(trust().textContent).toContain('1 of 1 cards'));
  }

  it('is green when every card matches and the read warned about nothing', async () => {
    await checkOnlyCard({});
    expect(trust().innerHTML).toContain('color-status-success');
  });

  it('is not green on a run whose seal does not verify, and says so', async () => {
    await checkOnlyCard({ warnings: ['the seal of this run does not verify'] });
    expect(trust().textContent).toContain('the seal of this run does not verify');
    expect(trust().innerHTML).not.toContain('color-status-success');
    expect(trust().innerHTML).toContain('color-status-failure');
  });

  it('is not green on any other warning about the scores, and repeats it', async () => {
    await checkOnlyCard({ warnings: ['Fields that looked like captured content were withheld.'] });
    expect(trust().textContent).toContain('captured content were withheld');
    expect(trust().innerHTML).not.toContain('color-status-success');
  });

  it('is not green on a cut list, and says that there may be more cards', async () => {
    await checkOnlyCard({ truncated: true });
    expect(trust().textContent).toContain('The list was cut, so there may be more cards');
    expect(trust().innerHTML).not.toContain('color-status-success');
  });

  it('while the server has not said what it can read, claims nothing about it', () => {
    capability.state = { state: 'pending' };
    render(<EvalEvidence />);
    expect(trust().textContent).toContain('Asking the server what it can check');
    expect(trust().textContent).not.toContain('has no read operations');
  });
});

describe('eval cards', () => {
  it('says that no signature is checked without a key, and sends none', async () => {
    render(<EvalEvidence />);
    await checkCard({}, '');
    expect(callsOf('eval-card-verify')).toEqual([{ ref: 'help@1.0.0' }]);
    const result = screen.getByTestId('card-check').textContent ?? '';
    expect(result).toContain('Signature not checked: no public key was given');
    expect(result).toContain('Claims to be signed by key:ab12');
    expect(result).toContain('No required calibration is missing');
    expect(document.body.textContent).not.toMatch(/\bverified\b/i);
  });

  it('sends the public key and marks the scores that name the same card', async () => {
    openRun();
    render(<EvalEvidence />);
    await within(scoresRegion()).findByText('judge-a');
    await checkCard({ key: 'pinned', signature_ok: true, ok: true, notice: 'who holds the key is not said' });
    expect(callsOf('eval-card-verify')).toEqual([{ ref: 'help@1.0.0', trusted_key: PUBLIC_KEY }]);
    expect(screen.getByTestId('card-check').textContent).toContain('Signature matches the public key you gave');
    expect(screen.getByTestId('card-check').textContent).toContain('who holds the key is not said');
    await waitFor(() => expect(rowOf('judge-a').textContent).toContain('matches your key'));
    expect(rowOf('dana').textContent).toContain('not checked');
    expect(trust().textContent).toContain('1 of 2 cards');
  });

  it('says that a signature does not match', async () => {
    openRun();
    render(<EvalEvidence />);
    await within(scoresRegion()).findByText('judge-a');
    await checkCard({ key: 'pinned', signature_ok: false, ok: false });
    expect(screen.getByTestId('card-check').textContent).toContain('Signature does not match the public key you gave');
    await waitFor(() => expect(rowOf('judge-a').textContent).toContain('no match'));
  });

  it('shows the fingerprint of the key it checked against', async () => {
    render(<EvalEvidence />);
    await checkCard({ key: 'pinned', signature_ok: true, ok: true, key_fingerprint: 'sha256:0f1e2d' });
    expect(screen.getByTestId('card-check').textContent).toContain('sha256:0f1e2d');
  });

  it('drops the result and the marks of one key when another key is pasted', async () => {
    openRun();
    render(<EvalEvidence />);
    await within(scoresRegion()).findByText('judge-a');
    await checkCard({ key: 'pinned', signature_ok: true, ok: true });
    await waitFor(() => expect(rowOf('judge-a').textContent).toContain('matches your key'));

    type('Public key (optional)', OTHER_KEY);
    expect(screen.queryByTestId('card-check')).toBeNull();
    await waitFor(() => expect(rowOf('judge-a').textContent).toContain('not checked'));
    expect(trust().textContent).toContain('No card signature checked');
  });

  // Built from pieces, so no scanner reads a key in this file.
  const secretBody = `MC4CAQAwBQYDK2Vw${'BCIEI'}${'C'.repeat(43)}`;
  it.each([
    ['a private key in PEM', pem(['PRI', 'VATE'].join(''), secretBody), 'This is a private key'],
    ['a private key as JWK', JSON.stringify({ kty: 'OKP', crv: 'Ed25519', x: 'x'.repeat(43), d: 'd'.repeat(43) }), 'This is a private key'],
    ['a private key as bare base64', secretBody, 'Paste one PEM Ed25519 public key'],
    ['a private key inside public key lines', pem('PUBLIC', secretBody), 'Paste one PEM Ed25519 public key'],
    ['a public key as JWK', JSON.stringify({ kty: 'OKP', crv: 'Ed25519', x: 'x'.repeat(43) }), 'Paste one PEM Ed25519 public key'],
  ])('never sends %s', (_what, text, said) => {
    render(<EvalEvidence />);
    type('Card (id@version)', 'help@1.0.0');
    type('Public key (optional)', text);
    expect(cards().textContent).toContain(said);
    expect(cards().textContent).toContain('Nothing was sent');
    const button = screen.getByRole('button', { name: 'Verify card' });
    expect(button).toHaveProperty('disabled', true);
    fireEvent.submit(button.closest('form')!);
    expect(api.consoleRead).not.toHaveBeenCalledWith('eval-card-verify', expect.anything(), expect.anything());
  });

  it('shows a card', async () => {
    render(<EvalEvidence />);
    type('Card (id@version)', 'help@1.0.0');
    press('Show card');
    await within(cards()).findByText('card_id');
    expect(callsOf('eval-card-show')).toEqual([{ ref: 'help@1.0.0' }]);
  });
});

describe('score definitions', () => {
  it('lists them, shows the versions of one, and looks one up', async () => {
    render(<EvalEvidence />);
    await within(definitions()).findByText('Is the answer useful?');
    expect(callsOf('eval-score-config-list')).toEqual([{}]);

    press('Versions of helpfulness');
    await waitFor(() => expect(callsOf('eval-score-config-show')).toEqual([{ name: 'helpfulness' }]));

    type('Name, name@version or digest', 'helpfulness@1');
    press('Show definition');
    await waitFor(() => expect(callsOf('eval-score-config-get')).toEqual([{ ref: 'helpfulness@1' }]));
  });

  it('says what to do when there is none', async () => {
    replies['eval-score-config-list'] = answer([]);
    render(<EvalEvidence />);
    await within(definitions()).findByText('No score definitions yet.');
    expect(definitions().textContent).toContain('nova eval score config add');
  });

  it('says a cut list with no definition is partial, not that there is none', async () => {
    replies['eval-score-config-list'] = answer([], { truncated: true });
    render(<EvalEvidence />);
    const notice = await within(definitions()).findByTestId('definitions-part');
    expect(notice.textContent).toContain('Partial: the server cut this list');
    expect(definitions().textContent).not.toContain('No score definitions yet');
  });
});

describe('commands that stay copy only', () => {
  const PARITY = parity as Record<string, { status: string; tab?: string }>;
  const evalCommands = Object.keys(PARITY).filter((name) => name.startsWith('nova eval '));
  const READS = ['nova eval score list', 'nova eval score config list', 'nova eval score config show', 'nova eval score config get', 'nova eval card show', 'nova eval card verify'];

  it('every eval command is on a screen or listed here with a reason', () => {
    const onScreen = evalCommands.filter((name) => PARITY[name].status === 'real-panel');
    expect([...onScreen, ...COPY_ONLY.map((c) => c.command)].sort()).toEqual([...evalCommands].sort());
  });

  it('the reads of this screen are classed as on the Eval screen', () => {
    for (const name of READS) {
      expect(READ_OPERATIONS[name], name).toBeTruthy();
      expect(PARITY[name], name).toMatchObject({ status: 'real-panel', tab: 'eval' });
    }
  });

  it('shows the command line that the command form would build', () => {
    for (const item of COPY_ONLY) {
      const def = COMMANDS.find((c) => c.name === item.command)!;
      expect(def, item.command).toBeTruthy();
      expect(item.line, item.command).toBe(commandParts(def, {}).map((p) => p.text).join(' '));
    }
  });

  it('shows each one with its reason and a link to its form', () => {
    render(<EvalEvidence />);
    for (const item of COPY_ONLY) {
      expect(item.why.length, item.command).toBeGreaterThan(10);
      const link = screen.getByRole('link', { name: `Open the form of ${item.command}`, hidden: true });
      expect(new URL(link.getAttribute('href')!, 'http://x').searchParams.get('cmd')).toBe(item.command);
      expect(document.body.textContent).toContain(item.why);
    }
  });
});
