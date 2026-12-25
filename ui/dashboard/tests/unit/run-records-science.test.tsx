/**
 * Records of a run → Science: what `nova science lab show` and `nova science instrument show`
 * print, read from the run record. A record that the model would refuse is never printed.
 */
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import RunRecordsPanel from '@/components/evidence/RunRecordsPanel';
import { LAB_BOUNDARY, NO_EXPERIMENT, NO_INSTRUMENTS, scienceCommand } from '@/components/evidence/ScienceSection';
import { ROW_LIMIT } from '@/lib/mediaProvenance';
import { readScience } from '@/lib/science';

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

type Over = Record<string, unknown>;
const experiment = (over: Over = {}) => ({
  schema_version: '0.1.0', lab_kind: 'cloud_lab', protocol_ref: D('1'), instrument_refs: [D('a'), D('b')],
  run_id: 'LAB-7', sim_to_real: 'real', outcome_digest: D('2'), started_at: '2026-12-25T10:00:00+00:00',
  node_ref: D('3'), experiment_digest: D('4'), ...over,
});
const instrument = (over: Over = {}) => ({
  schema_version: '0.1.0', instrument_id: 'spectro-01', instrument_class: 'mass spectrometer',
  firmware_digest: D('5'), calibration_ref: D('6'), calibration_timestamp: '2026-12-01T08:00:00Z',
  manufacturer_ref: 'vendor:acme', record_digest: D('a'), ...over,
});

const FULL = {
  lab_experiment: experiment(),
  instrument_provenance: [instrument(), instrument({ instrument_id: 'balance-02', instrument_class: 'balance', record_digest: D('b') })],
};

const run = (block?: unknown, extra: Over = {}) => ({
  run_id: 'R1', capsule_path: '~/runs/R1',
  manifest: block === undefined ? {} : { facets: { science_provenance: block } },
  ...extra,
});

const ok = (block: unknown) => {
  const view = readScience(run(block));
  if (view.kind !== 'ok') throw new Error(view.kind);
  return view;
};
const fitsExperiment = (value: unknown) => {
  const view = ok({ lab_experiment: value }).experiment;
  return view !== null && view !== 'unfit';
};
const fitsInstrument = (value: unknown) => {
  const view = ok({ instrument_provenance: [value] }).instruments;
  return view !== null && view !== 'unfit' && view.rows.length === 1;
};

async function show(detail: unknown) {
  mock.getRunManifest.mockResolvedValue(detail);
  const view = render(<RunRecordsPanel />);
  fireEvent.change(screen.getByLabelText('ID of the run'), { target: { value: 'R1' } });
  fireEvent.click(screen.getByRole('button', { name: 'Read record' }));
  fireEvent.click(await screen.findByRole('radio', { name: /^Science/ }));
  return view;
}

const region = () => screen.getByRole('region', { name: 'Science records of run R1' });
const bodyRows = (name: string) => within(screen.getByRole('table', { name })).getAllByRole('row').slice(1);
const commandText = (name: string) => screen.getByTestId(`science-command-${name}`).textContent;

beforeEach(() => { mock.getRunManifest.mockReset(); });

describe('the stored records', () => {
  it('shows what the two commands print, with one read', async () => {
    await show(run(FULL));
    expect(screen.getByRole('radio', { name: /^Science\s*3$/ })).toBeChecked();
    expect(screen.getByTestId('science-summary').textContent).toBe('Recorded: a lab experiment, 2 instrument records.');
    expect(region().textContent).toContain(LAB_BOUNDARY);
    const lab = bodyRows('Lab experiment').map((r) => r.textContent);
    const cut = (c: string) => `${D(c).slice(0, 19)}…`;
    expect(lab).toEqual([
      'Lab kindcloud_lab', 'Simulation or realreal', 'Run ID of the labLAB-7', `Protocol${cut('1')}`, `Outcome${cut('2')}`,
      'Started at2026-12-25T10:00:00+00:00', `Lineage node${cut('3')}`, 'Instrument references2', `Experiment digest${cut('4')}`,
    ]);
    const first = bodyRows('Instruments')[0];
    for (const text of ['spectro-01', 'mass spectrometer', cut('5'), cut('6'), '2026-12-01T08:00:00Z', 'vendor:acme', cut('a')]) {
      expect(first.textContent).toContain(text);
    }
    expect(within(first).getByTitle(D('5'))).toBeInTheDocument();
    expect(bodyRows('Instruments')[1].textContent).toContain('balance-02');
    expect(commandText('lab-show')).toBe('nova science lab show --capsule ~/runs/R1');
    expect(commandText('instrument-show')).toBe('nova science instrument show --capsule ~/runs/R1');
    expect(mock.getRunManifest).toHaveBeenCalledTimes(1);
  });

  it('says that the page checks nothing and shows the two verify commands, never one that writes', async () => {
    await show(run(FULL));
    expect(region().textContent).toContain('This page checks nothing');
    expect(commandText('lab-verify')).toBe('nova science lab verify --capsule ~/runs/R1');
    expect(commandText('receipt-verify')).toBe('nova science receipt verify --capsule ~/runs/R1');
    expect(region().textContent).not.toContain('receipt build');
    expect(region().textContent).not.toContain('--write');
  });

  it('keeps a path that needs quoting one word', () => {
    expect(scienceCommand('lab show', '/tmp/my runs/R1')).toBe("nova science lab show --capsule '/tmp/my runs/R1'");
  });

  it('says what was not declared, as the command does', async () => {
    await show(run({ lab_experiment: experiment({ started_at: undefined, node_ref: null, instrument_refs: undefined }) }));
    const lab = bodyRows('Lab experiment').map((r) => r.textContent);
    expect(lab).toContain('Started at(not declared)');
    expect(lab).toContain('Lineage node(none)');
    expect(lab).toContain('Instrument references0');
    expect(region().textContent).toContain(NO_INSTRUMENTS);
    expect(screen.getByTestId('science-summary').textContent).toBe('Recorded: a lab experiment.');
  });

  it('shows instruments with no experiment, and says there is no experiment', async () => {
    await show(run({ instrument_provenance: [instrument()] }));
    expect(screen.getByRole('radio', { name: /^Science\s*1$/ })).toBeChecked();
    expect(region().textContent).toContain(NO_EXPERIMENT);
    expect(screen.getByTestId('science-summary').textContent).toBe('Recorded: 1 instrument record.');
  });

  it('shows an empty state and the commands for a run with only a lineage and a receipt', async () => {
    await show(run({ hypothesis_experiment_result: [{ node_id: SECRET }], reproducibility_receipt: { bound_root: D('1') } }));
    expect(screen.getByRole('radio', { name: /^Science\s*none$/ })).toBeChecked();
    expect(region().textContent).toContain('This run recorded no lab experiment and no instrument.');
    for (const line of [LAB_BOUNDARY, NO_EXPERIMENT, NO_INSTRUMENTS]) expect(region().textContent).toContain(line);
    expect(screen.queryByTestId('science-summary')).toBeNull();
    expect(commandText('receipt-verify')).toContain('receipt verify');
    expect(document.body.textContent).not.toContain(SECRET);
  });

  it('reads a run with no facet as none, and a facet that is no mapping as malformed', async () => {
    expect(readScience(run()).kind).toBe('absent');
    expect(readScience(run(null)).kind).toBe('absent');
    await show(run([SECRET]));
    expect(screen.getByRole('radio', { name: /^Science\s*unreadable$/ })).toBeChecked();
    expect(screen.getByRole('alert').textContent).toContain('The science-provenance block of this run is malformed');
    expect(document.body.textContent).not.toContain(SECRET);
  });

  it('draws only declared fields, and cuts a long text', async () => {
    const long = `probe ${'x'.repeat(230)}`;
    await show(run({
      lab_experiment: experiment({ operator_note: SECRET }),
      instrument_provenance: [instrument({ instrument_id: long, location: SECRET })],
    }));
    expect(bodyRows('Instruments')[0].textContent).toContain(`${long.slice(0, 200)}…`);
    expect(bodyRows('Instruments')[0].textContent).not.toContain(long);
    expect(document.body.textContent).not.toContain(SECRET);
  });

  it('draws at most the row limit and says so', async () => {
    const many = Array.from({ length: ROW_LIMIT + 5 }, (_, i) => instrument({ record_digest: `sha256:${i.toString(16).padStart(64, '0')}` }));
    await show(run({ instrument_provenance: many }));
    expect(bodyRows('Instruments')).toHaveLength(ROW_LIMIT);
    expect(region().textContent).toContain(`Showing the first ${ROW_LIMIT} of ${ROW_LIMIT + 5}.`);
  });

  it('drops the record when the run id changes', async () => {
    await show(run(FULL));
    fireEvent.change(screen.getByLabelText('ID of the run'), { target: { value: 'R2' } });
    await waitFor(() => expect(screen.queryByTestId('science-summary')).toBeNull());
  });
});

describe('a record that does not fit is never printed', () => {
  it('counts an instrument by its position and shows nothing from it, a secret included', async () => {
    await show(run({
      instrument_provenance: [instrument(), instrument({ instrument_id: FAKE_KEY, instrument_class: SECRET, record_digest: D('b') })],
    }));
    expect(bodyRows('Instruments')).toHaveLength(1);
    expect(screen.getByText('Entry 2 does not fit the record shape and is not shown.')).toBeInTheDocument();
    expect(document.body.textContent).not.toContain(FAKE_KEY);
    expect(document.body.textContent).not.toContain(SECRET);
  });

  it('shows nothing of a lab experiment that does not fit', async () => {
    await show(run({ lab_experiment: experiment({ run_id: FAKE_KEY, note: SECRET }) }));
    expect(screen.getByRole('alert').textContent)
      .toBe('The lab experiment of this run does not fit the record shape, so nothing from it is shown.');
    expect(screen.queryByRole('table', { name: 'Lab experiment' })).toBeNull();
    expect(screen.getByTestId('science-summary').textContent).toBe('Recorded: a lab experiment that cannot be read.');
    expect(document.body.textContent).not.toContain(FAKE_KEY);
    expect(document.body.textContent).not.toContain(SECRET);
  });

  it('shows nothing of a list that is no list, and no row of a list the command refuses', async () => {
    const view = await show(run({ instrument_provenance: { note: SECRET } }));
    expect(screen.getByRole('alert').textContent).toContain('The list of instruments of this run does not fit');
    expect(screen.getByRole('radio', { name: /^Science\s*1$/ })).toBeChecked();
    expect(document.body.textContent).not.toContain(SECRET);
    view.unmount();
    await show(run({ instrument_provenance: [instrument(), instrument({ instrument_id: 'other' })] }));
    expect(screen.queryByRole('table', { name: 'Instruments' })).toBeNull();
    expect(region().textContent).toContain('Two instrument records share one record digest, so none is shown.');
    const many = Array.from({ length: 257 }, (_, i) => instrument({ record_digest: `sha256:${i.toString(16).padStart(64, '0')}` }));
    const big = ok({ instrument_provenance: many }).instruments;
    expect(big !== 'unfit' && big?.rows).toEqual([]);
    expect(big !== 'unfit' && big?.defects[0]).toBe('The run records more instruments than a capsule may hold, so none is shown.');
  });

  it('applies the field rules of the lab experiment model', () => {
    const refused: unknown[] = [
      'text', [experiment()],
      experiment({ lab_kind: 'robot' }), experiment({ sim_to_real: 'mixed' }), experiment({ run_id: '  ' }),
      experiment({ run_id: 'a\nb' }), experiment({ schema_version: null }), experiment({ protocol_ref: 'sha256:abc' }),
      experiment({ outcome_digest: undefined }), experiment({ experiment_digest: `${D('4')}\n` }),
      experiment({ node_ref: 'node-1' }), experiment({ capsule_root: 'x' }), experiment({ started_at: '2026-12-25T10:00:00' }),
      experiment({ instrument_refs: [D('a'), D('a')] }), experiment({ instrument_refs: D('a') }),
      experiment({ instrument_refs: ['spectro'] }),
    ];
    for (const value of refused) expect(fitsExperiment(value), JSON.stringify(value)).toBe(false);
    for (const value of [experiment(), experiment({ instrument_refs: null, capsule_root: D('9'), schema_version: undefined })]) {
      expect(fitsExperiment(value), JSON.stringify(value)).toBe(true);
    }
  });

  it('applies the field rules of the instrument model', () => {
    const refused: unknown[] = [
      instrument({ instrument_id: undefined }), instrument({ instrument_class: '' }), instrument({ manufacturer_ref: 7 }),
      instrument({ firmware_digest: D('A') }), instrument({ calibration_ref: null }), instrument({ record_digest: undefined }),
      instrument({ calibration_timestamp: '2026-12-01' }), instrument({ calibration_timestamp: null }),
      instrument({ calibration_timestamp: '2026-02-30T10:00Z' }),
    ];
    for (const value of refused) expect(fitsInstrument(value), JSON.stringify(value)).toBe(false);
    expect(fitsInstrument(instrument())).toBe(true);
    expect(fitsInstrument(instrument({ instrument_id: 'x'.repeat(256) }))).toBe(true);
    expect(fitsInstrument(instrument({ instrument_id: 'x'.repeat(257) }))).toBe(false);
  });

  it('refuses what a block may not hold, anywhere in it', () => {
    const extras: Over[] = [
      { telemetry: [1, 2] }, { 'Raw-Data': 'x' }, { sample_count: -1 }, { readings: 3 }, { api_token: 'x' },
      { note: 'password=hunter2x' }, { note: 'Authorization: Bearer abcdefgh' }, { note: 'data:text/plain;base64,AAAA' },
      { note: 'https://user:pw@example.org/x' }, { note: `key ${'Ab1c'.repeat(8)}` }, { note: 'y '.repeat(200) },
      { deep: { a: { b: { c: { d: { e: { f: { g: { h: 1 } } } } } } } } }, { list: Array.from({ length: 257 }, () => 1) },
    ];
    for (const over of extras) {
      expect(fitsInstrument(instrument(over)), JSON.stringify(over)).toBe(false);
      expect(fitsExperiment(experiment(over)), JSON.stringify(over)).toBe(false);
    }
    const allowed: Over[] = [
      { telemetry_digest: D('c') }, { sample_count: 12 }, { commit: 'a'.repeat(40) }, { site: 'lab 3, building A' },
      { url: 'https://vendor.example.org/spectro/manual' },
    ];
    for (const over of allowed) {
      expect(fitsInstrument(instrument(over)), JSON.stringify(over)).toBe(true);
      expect(fitsExperiment(experiment(over)), JSON.stringify(over)).toBe(true);
    }
  });
});
