/**
 * Records of a run → Conversation: what `nova consent show`, `nova hitl context show` and
 * `nova hitl handoff list` print, read from the run record. These records are about people: a
 * record that the model would refuse is never printed, and only declared fields are drawn.
 */
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import RunRecordsPanel from '@/components/evidence/RunRecordsPanel';
import {
  CONSENT_NOTICE, HITL_NOTICE, NO_CONSENTS, NO_HANDOFFS, conversationCommand,
} from '@/components/evidence/ConversationSection';
import { readConversation } from '@/lib/conversationRecords';
import { ROW_LIMIT } from '@/lib/mediaProvenance';
import { HIDDEN_ADDRESS } from '@/lib/shownText';

const mock = vi.hoisted(() => ({ getRunManifest: vi.fn() }));
vi.mock('@/lib/api', () => ({
  api: mock,
  ServeApiError: class ServeApiError extends Error {
    constructor(public status: number, message: string) { super(message); }
  },
}));

const D = (c: string) => `sha256:${c.repeat(64)}`;
const SECRET = 'SECRET-do-not-print';
// Built from two pieces, so no scanner reads the test file as holding a key.
const FAKE_KEY = `sk-${'proj-'}${'A1b2'.repeat(8)}`;
const EMAIL = 'jane.doe@example.org';
const SIG = `ed25519:${'A'.repeat(86)}`;
const KEY = `ed25519:${'b'.repeat(64)}`;

type Over = Record<string, unknown>;
const consent = (over: Over = {}) => ({
  consent_id: 'consent-0001', subject_ref: 'human:fp:9f2c4a1b7e0d5638', purpose: 'dpv:ServiceProvision',
  action: ['dpv:Store', 'dpv:Analyse'], given_at: '2026-12-01T09:00:00Z', expiry: '2027-12-01T09:00:00Z',
  withdrawable: true, receipt_digest: D('1'), ...over,
});
const item = (over: Over = {}) => ({ item_kind: 'diff', item_digest: D('2'), rendered_at: '2026-12-01T09:01:00Z', ...over });
const decision = (over: Over = {}) => ({
  turn_ref: 't2', shown_context: [item(), item({ item_kind: 'risk_note', item_digest: D('3') })], decision: 'approve',
  reason: 'risk_within_tolerance', decided_by: 'human:fp:9f2c4a1b7e0d5638', context_root: D('4'),
  decided_at: '2026-12-01T09:02:00Z', nf086_approval_ref: D('5'), ...over,
});
const handoff = (over: Over = {}) => ({
  turn_ref: 't2', from_party: 'agent:spiffe://nova/refunds', to_party: 'human:fp:9f2c4a1b7e0d5638',
  at: '2026-12-01T09:03:00Z', scope: ['refund_decision'], reason: 'over_limit', sig: D('6'), ...over,
});
const turn = (over: Over = {}) => ({
  turn_id: 't2', author: 'human:fp:9f2c4a1b7e0d5638', role: 'human', content_digest: D('7'), at: '2026-12-01T09:00:30Z', ...over,
});

const FULL = {
  turns: [turn()],
  consent: [consent(), consent({ consent_id: 'consent-0002', expiry: undefined, withdrawn_at: '2026-12-02T09:00:00Z', turn_ref: 't2' })],
  decision_context: [decision(), decision({ turn_ref: 't9', nf086_approval_ref: undefined })],
  handoff: [handoff(), handoff({ sig: SIG, signer: 'human:fp:9f2c4a1b7e0d5638', signer_key: KEY, run_id: 'R1' })],
};

const run = (block?: unknown, extra: Over = {}) => ({
  run_id: 'R1', capsule_path: '~/runs/R1',
  manifest: block === undefined ? {} : { facets: { conversation: block } },
  ...extra,
});

const ok = (block: unknown) => {
  const view = readConversation(run(block));
  if (view.kind !== 'ok') throw new Error(view.kind);
  return view;
};
type ListName = 'consents' | 'decisions' | 'handoffs';
const KEYS = { consents: 'consent', decisions: 'decision_context', handoffs: 'handoff' } as const;
const fits = (name: ListName, value: unknown) => {
  const list = ok({ [KEYS[name]]: [value] })[name];
  return list !== null && list !== 'unfit' && list.rows.length === 1;
};

async function show(detail: unknown) {
  mock.getRunManifest.mockResolvedValue(detail);
  const view = render(<RunRecordsPanel />);
  fireEvent.change(screen.getByLabelText('ID of the run'), { target: { value: 'R1' } });
  fireEvent.click(screen.getByRole('button', { name: 'Read record' }));
  fireEvent.click(await screen.findByRole('radio', { name: /^Conversation/ }));
  return view;
}

const region = () => screen.getByRole('region', { name: 'Conversation records of run R1' });
const bodyRows = (name: string) => within(screen.getByRole('table', { name })).getAllByRole('row').slice(1);
const commandText = (name: string) => screen.getByTestId(`conversation-command-${name}`).textContent;
const chooseTurn = (value: string) => fireEvent.change(screen.getByLabelText('Deciding turn'), { target: { value } });
const cut = (c: string) => `${D(c).slice(0, 19)}…`;

beforeEach(() => { mock.getRunManifest.mockReset(); });

describe('the stored records', () => {
  it('shows what the three commands print, with one read', async () => {
    await show(run(FULL));
    expect(screen.getByRole('radio', { name: /^Conversation\s*6$/ })).toBeChecked();
    expect(screen.getByTestId('conversation-summary').textContent)
      .toBe('Recorded: 2 consent receipts, 2 decision-context receipts, 2 handoffs.');
    expect(region().textContent).toContain(CONSENT_NOTICE);
    expect(region().textContent).toContain(HITL_NOTICE);
    const [first, second] = bodyRows('Consent receipts');
    for (const text of [
      '[0] consent-0001', cut('1'), 'human:fp:9f2c4a1b7e0d5638', 'dpv:ServiceProvision', 'dpv:Store, dpv:Analyse',
      '2026-12-01T09:00:00Z', 'expiry 2027-12-01T09:00:00Z', 'not withdrawn', 'withdrawable: true',
    ]) expect(first.textContent).toContain(text);
    for (const text of ['[1] consent-0002', 'turn t2', 'expiry -', 'withdrawn at 2026-12-02T09:00:00Z']) {
      expect(second.textContent).toContain(text);
    }
    const receipt = bodyRows('Decision-context receipts')[0];
    for (const text of [
      '[0] t2', 'approve', 'risk_within_tolerance', '2026-12-01T09:02:00Z', `[0] diff ${cut('2')} 2026-12-01T09:01:00Z`,
      `[1] risk_note ${cut('3')}`, cut('4'), `approval ${cut('5')}`,
    ]) expect(receipt.textContent).toContain(text);
    const [reference, signed] = bodyRows('Accountability handoffs');
    for (const text of ['[0] t2', 'agent:spiffe://nova/refunds', 'refund_decision', 'over_limit', cut('6')]) {
      expect(reference.textContent).toContain(text);
    }
    for (const text of [`${SIG.slice(0, 19)}…`, 'signer human:fp:9f2c4a1b7e0d5638', `key ${KEY.slice(0, 19)}…`, 'run R1']) {
      expect(signed.textContent).toContain(text);
    }
    expect(commandText('consent-show')).toBe('nova consent show --capsule ~/runs/R1');
    expect(commandText('context-show')).toBe('nova hitl context show --capsule ~/runs/R1 --turn <turn>');
    expect(commandText('handoff-list')).toBe('nova hitl handoff list --capsule ~/runs/R1');
    expect(mock.getRunManifest).toHaveBeenCalledTimes(1);
  });

  it('chooses a deciding turn without another read, and says what the command says for a turn with none', async () => {
    await show(run(FULL));
    chooseTurn('t9');
    expect(bodyRows('Decision-context receipts')).toHaveLength(1);
    expect(screen.getByRole('status').textContent).toBe('decision-context receipts: 2 recorded, 1 shown');
    expect(commandText('context-show')).toBe('nova hitl context show --capsule ~/runs/R1 --turn t9');
    chooseTurn('t404');
    expect(screen.queryByRole('table', { name: 'Decision-context receipts' })).toBeNull();
    expect(region().textContent).toContain('No decision-context receipt for turn t404.');
    expect(bodyRows('Consent receipts')).toHaveLength(2);
    expect(mock.getRunManifest).toHaveBeenCalledTimes(1);
  });

  it('says which checks the page does not make, and shows the commands for them', async () => {
    await show(run(FULL));
    expect(region().textContent).toContain('This page does not check a signed attestation');
    // Copy only says why.
    expect(region().textContent).toContain('needs two files, which the page does not take');
    expect(commandText('consent-verify')).toBe('nova consent verify --capsule ~/runs/R1');
    expect(commandText('context-verify')).toBe('nova hitl context verify --capsule ~/runs/R1');
    expect(commandText('consent-verify-attestation')).toBe(
      "nova consent verify-attestation --capsule ~/runs/R1 --attestation '<attestation>' --public-key <public_key>",
    );
    // A command that changes records is text to copy: no control here runs one.
    for (const control of within(region()).queryAllByRole('button')) {
      expect(control.textContent).not.toMatch(/record|withdraw|attest/i);
    }
    expect(region().textContent).not.toContain('--force-unseal');
    // No result of a check is drawn.
    for (const word of ['MATCH', 'DANGLING', 'Dangling', 'reference_only', 'key_binding', 'bound', 'valid']) {
      expect(screen.getAllByRole('table').map((t) => t.textContent).join(' ')).not.toContain(word);
    }
  });

  it('keeps a path or a turn that needs quoting one word', () => {
    expect(conversationCommand('context show', '/tmp/my runs/R1', 't;rm'))
      .toBe("nova hitl context show --capsule '/tmp/my runs/R1' --turn 't;rm'");
  });

  it('says what the commands say for a run with none', async () => {
    await show(run({ turns: [turn()] }));
    expect(screen.getByRole('radio', { name: /^Conversation\s*none$/ })).toBeChecked();
    expect(region().textContent).toContain('This run stored no consent receipt, decision-context receipt or handoff.');
    for (const line of [NO_CONSENTS, NO_HANDOFFS, CONSENT_NOTICE, HITL_NOTICE]) expect(region().textContent).toContain(line);
    expect(screen.queryByTestId('conversation-summary')).toBeNull();
    chooseTurn('t2');
    expect(region().textContent).toContain('No decision-context receipt for turn t2.');
  });

  it('reads a run with no facet as none, and a block that is no mapping as malformed', async () => {
    expect(readConversation(run()).kind).toBe('absent');
    expect(readConversation(run(null)).kind).toBe('absent');
    await show(run([SECRET]));
    expect(screen.getByRole('radio', { name: /^Conversation\s*unreadable$/ })).toBeChecked();
    expect(screen.getByRole('alert').textContent).toContain('The conversation block of this run is malformed');
    expect(document.body.textContent).not.toContain(SECRET);
  });

  it('draws only declared fields, never a turn of the thread, and cuts a long text', async () => {
    const long = `human:fp:${'a'.repeat(250)}`;
    await show(run({
      turns: [turn({ author: 'human:did:example:never-shown', note: SECRET })],
      consent: [consent({ subject_ref: long, location: SECRET })],
      decision_context: [decision({ note: SECRET })],
      handoff: [handoff({ note: SECRET })],
      rationale: [{ anything: SECRET }],
    }));
    expect(bodyRows('Consent receipts')[0].textContent).toContain(`${long.slice(0, 200)}…`);
    expect(bodyRows('Consent receipts')[0].textContent).not.toContain(long);
    expect(document.body.textContent).not.toContain(SECRET);
    expect(document.body.textContent).not.toContain('never-shown');
  });

  it('draws at most the row limit and the item limit, and says so', async () => {
    await show(run({
      consent: Array.from({ length: ROW_LIMIT + 5 }, (_, i) => consent({ consent_id: `c${i}` })),
      decision_context: [decision({ shown_context: Array.from({ length: 23 }, () => item()) })],
    }));
    expect(bodyRows('Consent receipts')).toHaveLength(ROW_LIMIT);
    expect(region().textContent).toContain(`Showing the first ${ROW_LIMIT} of ${ROW_LIMIT + 5}.`);
    expect(bodyRows('Decision-context receipts')[0].textContent).toContain('and 3 more shown items');
  });

  it('reads at most the entries the model reads', () => {
    const list = ok({ consent: Array.from({ length: 10_001 }, () => consent()) }).consents;
    if (list === null || list === 'unfit') throw new Error('no list');
    expect(list.total).toBe(10_001);
    expect(list.rows).toHaveLength(10_000);
    expect(list.defects).toEqual(['The run records more than 10,000 entries in this list; the rest are not read.']);
  });

  it('drops the record when the run id changes', async () => {
    await show(run(FULL));
    fireEvent.change(screen.getByLabelText('ID of the run'), { target: { value: 'R2' } });
    await waitFor(() => expect(screen.queryByTestId('conversation-summary')).toBeNull());
  });
});

describe('a record that does not fit is never printed', () => {
  it('counts each entry by its position and shows nothing from it, an address and a secret included', async () => {
    await show(run({
      turns: [turn()],
      consent: [consent(), consent({ subject_ref: `human:${EMAIL}`, purpose: SECRET })],
      decision_context: [decision(), decision({ turn_ref: 't9', decided_by: EMAIL, reason: `${SECRET} ${FAKE_KEY}` })],
      handoff: [handoff({ to_party: `human:${EMAIL}`, reason: FAKE_KEY }), handoff({ prompt: FAKE_KEY })],
    }));
    expect(bodyRows('Consent receipts')).toHaveLength(1);
    expect(bodyRows('Decision-context receipts')).toHaveLength(1);
    expect(screen.queryByRole('table', { name: 'Accountability handoffs' })).toBeNull();
    expect(screen.getAllByText('Entry 1 does not fit the record shape and is not shown.')).toHaveLength(1);
    expect(screen.getAllByText('Entry 2 does not fit the record shape and is not shown.')).toHaveLength(3);
    for (const text of [EMAIL, SECRET, FAKE_KEY, 't9']) expect(document.body.innerHTML).not.toContain(text);
  });

  it('shows no decision or handoff of a thread that does not fit, and still the consent receipts', async () => {
    await show(run({ ...FULL, turns: [turn({ author: EMAIL })] }));
    expect(screen.getByRole('alert').textContent).toContain('facets.conversation is malformed');
    expect(bodyRows('Consent receipts')).toHaveLength(2);
    expect(screen.queryByRole('table', { name: 'Decision-context receipts' })).toBeNull();
    expect(screen.queryByRole('table', { name: 'Accountability handoffs' })).toBeNull();
    expect(screen.getByTestId('conversation-summary').textContent)
      .toBe('Recorded: 2 consent receipts, a conversation thread that cannot be read.');
    expect(screen.getByRole('radio', { name: /^Conversation\s*6$/ })).toBeChecked();
    expect(document.body.innerHTML).not.toContain(EMAIL);
    expect(document.body.textContent).not.toContain('refund_decision');
    expect(commandText('handoff-list')).toContain('handoff list');
  });

  it('applies the rules of the thread model', () => {
    const readable = (block: Over) => ok(block).threadFits;
    const refused: Over[] = [
      { turns: null }, { turns: {} }, { turns: ['t'] }, { schema_version: 1 }, { session_ref: 'session-1' },
      { turns: [turn({ turn_id: ' ' })] }, { turns: [turn({ turn_id: 3 })] }, { turns: [turn({ parent_turn_id: '' })] },
      { turns: [turn({ author: 'jane' })] }, { turns: [turn({ role: 'agent' })] }, { turns: [turn({ role: 'bot', author: 'bot:abc' })] },
      { turns: [turn({ content_digest: 'what was said' })] }, { turns: [turn({ at: 'today' })] }, { turns: [turn({ at: undefined })] },
    ];
    for (const block of refused) expect(readable(block), JSON.stringify(block)).toBe(false);
    const allowed: Over[] = [
      {}, { turns: [] }, { session_ref: D('1'), schema_version: '0.1.0' },
      { turns: [turn({ at: '2026-12-01', parent_turn_id: 't1', extra: { any: 'value' } })] },
      { turns: [turn({ at: '2026-12-01T09:00:00' })] },
    ];
    for (const block of allowed) expect(readable(block), JSON.stringify(block)).toBe(true);
  });

  it('applies the field rules of the consent model', () => {
    const refused: unknown[] = [
      'text', consent({ consent_id: 'a b' }), consent({ consent_id: EMAIL }), consent({ subject_ref: 'agent:fp:9f2c4a1b7e0d5638' }),
      consent({ subject_ref: 'Jane Doe' }), consent({ subject_ref: 'human:Jane Doe' }), consent({ subject_ref: `human:${'a'.repeat(507)}` }),
      consent({ purpose: 'to help with a refund' }), consent({ action: 'dpv:Store' }), consent({ action: [] }),
      consent({ action: ['dpv:Store', 'dpv:Store'] }), consent({ action: Array.from({ length: 33 }, (_, i) => `a${i}`) }),
      consent({ given_at: 'yesterday' }), consent({ given_at: undefined }), consent({ expiry: '2026-12-01T09:00:00Z' }),
      consent({ expiry: '2026-12-01T10:00:00+02:00' }), consent({ withdrawable: 'false' }),
      consent({ withdrawable: false, withdrawn_at: '2026-12-02T09:00:00Z' }), consent({ withdrawn_at: '2026-11-30T09:00:00Z' }),
      consent({ receipt_digest: 'sha256:abc' }), consent({ turn_ref: 'two words' }), consent({ turn_ref: 't\u00851' }),
      consent({ user_message: 'x' }), consent({ 'Reason-Text': 'x' }), consent({ extra: { nested: 1 } }),
      consent({ extra: 'x'.repeat(513) }),
    ];
    for (const value of refused) expect(fits('consents', value), JSON.stringify(value)).toBe(false);
    for (const value of [
      consent(), consent({ expiry: null, withdrawn_at: '2026-12-01T09:00:00Z', turn_ref: null, source: 'form', n: 3 }),
      consent({ given_at: '2026-12-01', expiry: '2026-12-02' }),
    ]) expect(fits('consents', value), JSON.stringify(value)).toBe(true);
  });

  it('applies the field rules of the decision-context model', () => {
    const refused: unknown[] = [
      decision({ turn_ref: '' }), decision({ shown_context: [] }), decision({ shown_context: {} }),
      decision({ shown_context: [item({ label: 'x' })] }), decision({ shown_context: [item({ item_kind: 'a'.repeat(65) })] }),
      decision({ shown_context: [item({ item_digest: 'the diff' })] }), decision({ shown_context: [item({ rendered_at: null })] }),
      decision({ shown_context: Array.from({ length: 1025 }, () => item()) }),
      decision({ decision: 'I approve this' }), decision({ reason: 'Jane said so' }), decision({ decided_by: 'agent:abc' }),
      decision({ context_root: null }), decision({ decided_at: 'x' }), decision({ nf086_approval_ref: 'ticket-1' }),
      decision({ raw_input: 'x' }),
    ];
    for (const value of refused) expect(fits('decisions', value), JSON.stringify(value)).toBe(false);
    expect(fits('decisions', decision({ reason: D('9'), decided_at: undefined }))).toBe(true);
  });

  it('applies the field rules of the handoff model', () => {
    const fp = 'human:fp:9f2c4a1b7e0d5638';
    const signed = { sig: SIG, signer: fp, signer_key: KEY };
    const refused: unknown[] = [
      handoff({ from_party: 'system:queue' }), handoff({ from_party: 'agent:fp:abcd' }), handoff({ from_party: fp }),
      handoff({ from_party: 'human:fp:9F2C4A1B7E0D5638' }), handoff({ from_party: `agent:fp:${'9f2c4a1b7e0d5638'.repeat(2)}` }),
      handoff({ from_party: 'agent:Straße', to_party: 'agent:strasse' }), handoff({ scope: [] }),
      handoff({ scope: ['a', 'a'] }), handoff({ reason: 'because Jane asked' }), handoff({ sig: 'signed' }),
      handoff({ at: 'x' }), handoff({ run_id: 'a b' }), handoff({ signer: EMAIL }), handoff({ signer_key: KEY }),
      handoff({ ...signed, signer: undefined }), handoff({ ...signed, signer_key: undefined }),
      handoff({ ...signed, signer: 'human:someone-else' }), handoff({ ...signed, signer_key: 'ed25519:short' }),
    ];
    for (const value of refused) expect(fits('handoffs', value), JSON.stringify(value)).toBe(false);
    for (const value of [handoff(), handoff(signed), handoff({ signer: 'agent:other-signer', run_id: null })]) {
      expect(fits('handoffs', value), JSON.stringify(value)).toBe(true);
    }
  });

  it('shows nothing of a list that is no list', async () => {
    await show(run({ consent: { note: SECRET }, handoff: null }));
    expect(screen.getAllByRole('alert').map((a) => a.textContent).join(' '))
      .toContain('The list of consent receipts of this run does not fit');
    expect(screen.getAllByRole('alert').map((a) => a.textContent).join(' '))
      .toContain('The list of handoffs of this run does not fit');
    expect(screen.getByRole('radio', { name: /^Conversation\s*2$/ })).toBeChecked();
    expect(document.body.textContent).not.toContain(SECRET);
  });

  it('shows a record whose turn is an address, or whose person has another form of the @, without it', async () => {
    const wide = `human:jane.doe\uff20example.org`;
    await show(run({
      turns: [turn({ turn_id: EMAIL, author: wide })],
      consent: [consent({ turn_ref: EMAIL, subject_ref: wide })],
      decision_context: [decision({ turn_ref: EMAIL, decided_by: wide }), decision({ turn_ref: 't9' })],
      handoff: [handoff({ turn_ref: EMAIL, to_party: wide, signer: wide })],
    }));
    expect(bodyRows('Consent receipts')).toHaveLength(1);
    expect(bodyRows('Decision-context receipts')).toHaveLength(2);
    expect(bodyRows('Accountability handoffs')).toHaveLength(1);
    expect(within(region()).getAllByText(HIDDEN_ADDRESS, { exact: false }).length).toBeGreaterThanOrEqual(7);
    for (const text of ['jane.doe', 'example.org']) expect(document.body.innerHTML).not.toContain(text);
    // Someone who knows the turn still finds its receipt.
    chooseTurn(EMAIL);
    expect(bodyRows('Decision-context receipts')).toHaveLength(1);
  });
});
