/**
 * Records of a run → Trust and liability: what `nova model chain show`, `nova trust-path show` and
 * `nova insurance liability show` print, read from the run record. Each record is shown whole or
 * not at all, as its command prints it.
 */
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import RunRecordsPanel from '@/components/evidence/RunRecordsPanel';
import {
  LIABILITY_BOUNDARY, LIABILITY_TITLE, MODEL_BOUNDARY, NO_CHAIN, NO_LIABILITY, NO_PATH, TRUST_BOUNDARY,
  UNVERIFIED, trustCommand,
} from '@/components/evidence/TrustSection';
import { ROW_LIMIT } from '@/lib/mediaProvenance';
import { HIDDEN_SECRET } from '@/lib/shownText';
import { readTrustRecords } from '@/lib/trustRecords';

const mock = vi.hoisted(() => ({ getRunManifest: vi.fn() }));
vi.mock('@/lib/api', () => ({
  api: mock,
  ServeApiError: class ServeApiError extends Error {
    constructor(public status: number, message: string) { super(message); }
  },
}));

const D = (c: string) => `sha256:${c.repeat(64)}`;
const cut = (c: string) => `${D(c).slice(0, 19)}…`;
const SECRET = 'SECRET-do-not-print';
// Built from two pieces, so no scanner reads the test file as holding a key.
const FAKE_KEY = `sk-${'proj-'}${'A1b2'.repeat(8)}`;

type Over = Record<string, unknown>;
const checkpoint = (over: Over = {}) => ({ stage: 'base', checkpoint_id: 'base-8b', checkpoint_digest: D('1'), ...over });
const facet = (over: Over = {}) => ({
  schema_version: '0.1.0', model_id: 'acme/assistant-8b',
  checkpoint_chain: [
    checkpoint(),
    checkpoint({ stage: 'sft', checkpoint_id: 'sft-v3', checkpoint_digest: D('2'), parent: D('1'), attestation_ref: 'oci://registry/att' }),
    checkpoint({ stage: 'merged', checkpoint_id: 'merge-1', checkpoint_digest: D('3'), parent: [D('1'), D('2')] }),
  ],
  checkpoint_chain_head: D('4'), ...over,
});
const hop = (over: Over = {}) => ({
  from_org: 'org:alpha', to_org: 'org:beta', statement_digest: D('5'), anchor_digest: D('a'),
  signature: 'AAAA', subject_public_key: 'BBBB', max_path_length: 1, ...over,
});
const PATH = [hop(), hop({ from_org: 'org:beta', to_org: 'spiffe://gamma.example', statement_digest: D('6'), max_path_length: null })];
const edge = (over: Over = {}) => ({ role: 'principal', party_ref: D('b'), ...over });
const CHAIN = [
  edge(),
  edge({ role: 'agent', party_ref: D('c'), acted_as_ref: D('b'), basis_ref: D('d'), contribution_marker: 'recorded' }),
];

const FULL = { model_provenance: facet(), federation: { trust_path: PATH }, risk_transfer: { liability_chain: CHAIN } };

const run = (facets?: unknown, extra: Over = {}) => ({
  run_id: 'R1', capsule_path: '~/runs/R1', manifest: facets === undefined ? {} : { facets }, ...extra,
});
const read = (facets: unknown) => readTrustRecords(run(facets));
const modelOf = (value: unknown) => read({ model_provenance: value }).model;
const pathOf = (value: unknown) => read({ federation: { trust_path: value } }).trustPath;
const liabilityOf = (value: unknown) => read({ risk_transfer: { liability_chain: value } }).liability;

async function show(detail: unknown) {
  mock.getRunManifest.mockResolvedValue(detail);
  const view = render(<RunRecordsPanel />);
  fireEvent.change(screen.getByLabelText('ID of the run'), { target: { value: 'R1' } });
  fireEvent.click(screen.getByRole('button', { name: 'Read record' }));
  fireEvent.click(await screen.findByRole('radio', { name: /^Trust and liability/ }));
  return view;
}

const region = () => screen.getByRole('region', { name: 'Trust and liability records of run R1' });
const bodyRows = (name: string | RegExp) => within(screen.getByRole('table', { name })).getAllByRole('row').slice(1);
const commandText = (name: string) => screen.getByTestId(`trust-command-${name}`).textContent;
const kindName = (n: string) => new RegExp(`^Trust and liability\\s*${n}$`);

beforeEach(() => { mock.getRunManifest.mockReset(); });

describe('the stored records', () => {
  it('shows what the three commands print, with one read', async () => {
    await show(run(FULL));
    expect(screen.getByRole('radio', { name: kindName('7') })).toBeChecked();
    expect(screen.getByTestId('trust-summary').textContent)
      .toBe('Recorded: a checkpoint chain of 3 hops, a trust path of 2 hops, a liability chain of 2 entries.');
    for (const line of [MODEL_BOUNDARY, TRUST_BOUNDARY, LIABILITY_BOUNDARY]) expect(region().textContent).toContain(line);

    expect(region().textContent).toContain('Model: acme/assistant-8b');
    const hops = bodyRows('Checkpoint chain');
    expect(hops.map((r) => within(r).getByRole('rowheader').textContent)).toEqual(['[0] base-8b', '[1] sft-v3', '[2] merge-1']);
    expect(hops[0].textContent).toContain('none (root)');
    expect(hops[0].textContent).toContain(cut('1'));
    expect(within(hops[2]).getAllByTitle(D('2'))).toHaveLength(1);
    expect(within(hops[2]).getAllByTitle(D('1'))).toHaveLength(1);
    expect(hops[2].textContent).toContain('merged');

    expect(region().textContent).toContain(`2 hop(s) - ${UNVERIFIED}`);
    const [first, second] = bodyRows('Trust path');
    for (const text of ['[0]', 'From organisation: org:alpha', 'To organisation: org:beta', cut('5'), cut('a'), 'Maximum path length: 1']) {
      expect(first.textContent).toContain(text);
    }
    expect(second.textContent).toContain('spiffe://gamma.example');
    expect(second.textContent).toContain('Maximum path length: -');

    const [principal, agent] = bodyRows(new RegExp('^Liability-attribution chain'));
    expect(screen.getByRole('heading', { name: `${LIABILITY_TITLE} (2)` })).toBeInTheDocument();
    expect(principal.textContent).toBe(`[0] principalParty: ${cut('b')}Acted as: -Basis: -Contribution: none`);
    expect(agent.textContent).toBe(`[1] agentParty: ${cut('c')}Acted as: ${cut('b')}Basis: ${cut('d')}Contribution: recorded`);
    expect(mock.getRunManifest).toHaveBeenCalledTimes(1);
  });

  it('works nothing out and shows nothing the commands do not print', async () => {
    await show(run({ ...FULL, model_provenance: facet({ verified: { chain_walk_ok: true } }) }));
    const text = region().textContent!;
    expect(text).toContain('this page does not walk it');
    expect(text).toContain('This page checks nothing');
    // The stored head, the attestation reference, the signature and the key are not printed by `show`.
    for (const absent of [cut('4'), 'oci://registry/att', 'AAAA', 'BBBB', 'chain_walk_ok']) expect(text).not.toContain(absent);
    expect(document.body.innerHTML).not.toContain(D('4'));
  });

  it('shows the commands to copy, the two verify commands among them, and none that writes', async () => {
    await show(run(FULL));
    expect(commandText('chain-show')).toBe('nova model chain show --capsule ~/runs/R1');
    expect(commandText('path-show')).toBe('nova trust-path show --capsule ~/runs/R1');
    expect(commandText('liability-show')).toBe('nova insurance liability show --capsule ~/runs/R1');
    expect(commandText('chain-verify')).toBe('nova model chain verify --capsule ~/runs/R1');
    expect(commandText('path-verify')).toBe('nova trust-path verify --capsule ~/runs/R1 --anchor <anchor>');
    const lines = screen.getAllByTestId(/^trust-command-/).map((e) => e.textContent).join('\n');
    for (const flag of ['--write', '--chain ', '--force-unseal']) expect(lines).not.toContain(flag);
  });

  it('keeps a path that needs quoting one word', () => {
    expect(trustCommand('liability show', '/tmp/my runs/R1')).toBe("nova insurance liability show --capsule '/tmp/my runs/R1'");
  });

  it('says what each command says when nothing is recorded', async () => {
    await show(run({ federation: { exchange: SECRET }, risk_transfer: { actuarial: SECRET } }));
    expect(screen.getByRole('radio', { name: kindName('none') })).toBeChecked();
    expect(region().textContent).toContain('This run recorded no model provenance, trust path or liability chain.');
    expect(screen.queryByTestId('trust-summary')).toBeNull();
    for (const line of ['Model: -', NO_CHAIN, NO_PATH, NO_LIABILITY]) expect(region().textContent).toContain(line);
    expect(region().textContent).not.toContain('UNVERIFIED');
    expect(document.body.textContent).not.toContain(SECRET);
  });

  it('reads an empty liability list and a model block that is no mapping as not recorded', () => {
    expect(liabilityOf([])).toBeNull();
    for (const value of [null, 'text', [1]]) expect(modelOf(value)).toBeNull();
    expect(read({ federation: 'text' }).trustPath).toBeNull();
    expect(read({ risk_transfer: null }).liability).toBeNull();
    expect(read('text').total).toBe(0);
    // Unlike the two other blocks, this one is an error to its command.
    expect(read({ risk_transfer: [SECRET] }).liability).toBe('unfit');
    // A key that is there with no path under it is a malformed path, not an absent one.
    expect(pathOf(null)).toBe('unfit');
  });

  it('shows a model with no chain as the command does', async () => {
    await show(run({ model_provenance: { model_id: 'm-1' } }));
    expect(screen.getByRole('radio', { name: kindName('1') })).toBeChecked();
    expect(screen.getByTestId('trust-summary').textContent).toBe('Recorded: a model ID with no checkpoint chain.');
    expect(region().textContent).toContain('Model: m-1');
    expect(region().textContent).toContain(NO_CHAIN);
  });

  it('writes a character that is not printable as its code, and cuts a long text', async () => {
    const long = 'x'.repeat(230);
    await show(run({
      model_provenance: facet({
        model_id: 'a\u202Eb\nc d', note: SECRET,
        checkpoint_chain: [checkpoint({ checkpoint_id: long, operator_note: SECRET })],
      }),
      risk_transfer: { liability_chain: [edge({ label: SECRET })] },
    }));
    expect(region().textContent).toContain('Model: a\\u202eb\\u000ac d');
    expect(bodyRows('Checkpoint chain')[0].textContent).toContain(`${long.slice(0, 200)}…`);
    expect(bodyRows('Checkpoint chain')[0].textContent).not.toContain(long);
    expect(document.body.textContent).not.toContain(SECRET);
  });

  it('draws at most the row limit and 20 parents, and says so', async () => {
    const many = Array.from({ length: ROW_LIMIT + 5 }, (_, i) => checkpoint({ checkpoint_id: `c${i}` }));
    many[0] = checkpoint({ parent: Array.from({ length: 23 }, () => D('2')) });
    await show(run({ model_provenance: facet({ checkpoint_chain: many }) }));
    expect(bodyRows('Checkpoint chain')).toHaveLength(ROW_LIMIT);
    expect(within(bodyRows('Checkpoint chain')[0]).getAllByTitle(D('2'))).toHaveLength(20);
    expect(bodyRows('Checkpoint chain')[0].textContent).toContain('and 3 more parents');
    expect(region().textContent).toContain(`Showing the first ${ROW_LIMIT} of ${ROW_LIMIT + 5}.`);
  });

  it('drops the record when the run id changes', async () => {
    await show(run(FULL));
    fireEvent.change(screen.getByLabelText('ID of the run'), { target: { value: 'R2' } });
    await waitFor(() => expect(screen.queryByTestId('trust-summary')).toBeNull());
  });
});

describe('a record that does not fit is never printed', () => {
  it('shows nothing of a record with one value its model refuses, a secret included', async () => {
    await show(run({
      model_provenance: facet({ model_id: SECRET, model_signing_ref: FAKE_KEY }),
      federation: { trust_path: [hop({ from_org: SECRET }), hop({ note: FAKE_KEY })] },
      risk_transfer: { liability_chain: [edge(), edge({ role: 'vendor', party_ref: FAKE_KEY, label: SECRET })] },
    }));
    expect(screen.getAllByRole('alert').map((a) => a.textContent)).toEqual([
      'The model-provenance record of this run does not fit the record shape, so nothing from it is shown.',
      'The trust path of this run does not fit the record shape, so nothing from it is shown.',
      'The liability chain of this run does not fit the record shape, so nothing from it is shown.',
    ]);
    expect(screen.queryAllByRole('table')).toEqual([]);
    expect(screen.getByRole('radio', { name: kindName('3') })).toBeChecked();
    expect(screen.getByTestId('trust-summary').textContent).toBe(
      'Recorded: a model-provenance record that cannot be read, a trust path that cannot be read, a liability chain that cannot be read.',
    );
    expect(document.body.textContent).not.toContain(SECRET);
    expect(document.body.textContent).not.toContain(FAKE_KEY);
    // The commands that print what is wrong are still offered.
    expect(commandText('chain-show')).toContain('chain show');
    expect(commandText('path-show')).toContain('trust-path show');
    expect(commandText('liability-show')).toContain('liability show');
  });

  it('applies the rules of the model-provenance facet to the whole of it', () => {
    const refused: Over[] = [
      { model_id: undefined }, { model_id: 7 }, { schema_version: null }, { model_signing_ref: 'file.json' },
      { slsa_provenance_ref: `https://x.example/${'a'.repeat(2048)}` }, { data_card_refs: null },
      { data_card_refs: [{ card_digest: D('1'), dataset_version: '  ' }] },
      { data_card_refs: [{ card_digest: 'https://x.example/card', dataset_version: '1' }] },
      { data_card_refs: [{ card_digest: D('1'), dataset_version: '1', unbound: 'maybe' }] },
      { checkpoint_chain: {} }, { checkpoint_chain: [checkpoint({ stage: 'distil' })] },
      { checkpoint_chain: [checkpoint({ checkpoint_id: ' ' })] }, { checkpoint_chain: [checkpoint({ checkpoint_digest: `${D('1')}\n` })] },
      { checkpoint_chain: [checkpoint({ parent: 'base' })] }, { checkpoint_chain: [checkpoint({ parent: [D('1'), null] })] },
      { checkpoint_chain: [checkpoint({ attestation_ref: 'x://a b' })] }, { checkpoint_chain_head: D('A') },
      { weight_fingerprint: { fingerprint_scheme: 'sha', fingerprint_digest: D('1') } },
      { fingerprint_check: { status: 'ok' } }, { verified: { signature_ok: 'sure' } }, { bound_root: 'x' },
      { registered_models: [{ registry: 'r', name: '', version: '1', resolved_at: 't' }] },
      { registered_models: [{ registry: 'r', name: 'n', version: '1', resolved_at: 't', basis: 'observed' }] },
    ];
    for (const over of refused) expect(modelOf(facet(over)), JSON.stringify(over)).toBe('unfit');
    for (const over of [{}, { checkpoint_chain: null }, { verified: { acyclic: 'yes', signature_ok: null }, weight_fingerprint: null }]) {
      expect(modelOf(facet(over)), JSON.stringify(over)).not.toBe('unfit');
    }
  });

  it('applies the rules of the trust path', () => {
    const refused: unknown[] = [
      'text', {}, [], [1], Array.from({ length: 17 }, () => hop()),
      [hop({ note: 'x' })], [hop({ from_org: 'two words' })], [hop({ to_org: '' })], [hop({ to_org: 'x'.repeat(257) })],
      [hop({ statement_digest: 'x' })], [hop({ anchor_digest: undefined })], [hop({ signature: 'AAA' })],
      [hop({ signature: 'A'.repeat(132) })], [hop({ subject_public_key: 'PRIVATE=' })], [hop({ subject_public_key: undefined })],
      [hop({ max_path_length: 17 })], [hop({ max_path_length: -1 })], [hop({ max_path_length: 1.5 })],
    ];
    for (const value of refused) expect(pathOf(value), JSON.stringify(value)).toBe('unfit');
    expect(pathOf(Array.from({ length: 16 }, () => hop()))).toHaveLength(16);
    expect(pathOf({ hops: [hop({ max_path_length: undefined })], other: 1 })).toHaveLength(1);
  });

  it('applies the rules of the liability chain, the chain as a whole included', () => {
    const acting = (party: string, as: string) => edge({ role: 'agent', party_ref: D(party), acted_as_ref: D(as) });
    const refused: unknown[] = [
      'text', { liability_chain: [] }, [1],
      [edge({ role: 'insurer' })], [edge({ party_ref: 'acme' })], [edge({ party_ref: undefined })],
      [edge({ contribution_marker: 'recorded' })], [edge({ contribution_marker: 'proven' })], [edge({ contribution_marker: null })],
      [edge({ acted_as_ref: D('b') })], [edge({ basis_ref: 'contract' })],
      [edge({ at_fault: false })], [edge({ extra: { 'Is-Covered': true } })], [edge({ note: 'x'.repeat(257) })],
      [edge(), edge()], [edge(), acting('c', 'e')], [acting('b', 'c'), acting('c', 'b')],
      [edge(), edge({ role: 'agent', party_ref: D('c') }), acting('d', 'e'), acting('e', 'f'), acting('f', 'd')],
      Array.from({ length: 65 }, (_, i) => edge({ party_ref: `sha256:${i.toString(16).padStart(64, '0')}` })),
    ];
    for (const value of refused) expect(liabilityOf(value), JSON.stringify(value).slice(0, 200)).toBe('unfit');
    expect(liabilityOf([edge(), acting('c', 'b'), acting('d', 'c'), edge({ role: 'vendor' })])).toHaveLength(4);
  });

  it('shows a model, a checkpoint or an organisation whose name holds a credential without the name', async () => {
    const url = `s3://jane:${SECRET}@models.example/base`;
    await show(run({
      model_provenance: facet({
        model_id: `acme/${FAKE_KEY}`,
        checkpoint_chain: [checkpoint({ checkpoint_id: url }), checkpoint({ stage: 'sft', checkpoint_id: 'hf://acme/base@v2', checkpoint_digest: D('2') })],
      }),
      federation: { trust_path: [hop({ from_org: `spiffe://jane:${SECRET}@alpha.example` })] },
    }));
    expect(within(region()).getAllByText(HIDDEN_SECRET, { exact: false }).length).toBeGreaterThanOrEqual(3);
    expect(region()).toHaveTextContent('hf://acme/base@v2');
    expect(region()).toHaveTextContent('org:beta');
    for (const text of [SECRET, FAKE_KEY]) expect(document.body.innerHTML).not.toContain(text);
  });

  it('finds a credential that the cut would have left half shown', () => {
    const model = modelOf(facet({ model_id: `${'m/'.repeat(95)}${FAKE_KEY}` }));
    expect(model).toMatchObject({ id: HIDDEN_SECRET });
  });
});
