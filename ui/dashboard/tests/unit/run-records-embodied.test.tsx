/**
 * Records of a run → Embodied: what `nova embodied odd show`, `sim2real show`, `teleop list` and
 * `timing show` print, read from the run record. A record or an entry that the model would refuse
 * is never printed.
 */
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import {
  BOUNDARY, NO_EXCURSIONS, NO_ODD, NO_SIM2REAL, NO_TELEOP, NO_TIMING, TELEOP_NOTE, TIMING_NOTE, UNBOUND,
  VERDICT_NULL, embodiedCommand,
} from '@/components/evidence/EmbodiedSection';
import RunRecordsPanel from '@/components/evidence/RunRecordsPanel';
import { readEmbodied } from '@/lib/embodied';
import { ROW_LIMIT } from '@/lib/mediaProvenance';
import { HIDDEN_SECRET } from '@/lib/shownText';

const mock = vi.hoisted(() => ({ getRunManifest: vi.fn() }));
vi.mock('@/lib/api', () => ({
  api: mock,
  ServeApiError: class ServeApiError extends Error {
    constructor(public status: number, message: string) { super(message); }
  },
}));

const D = (c: string) => `sha256:${c.repeat(64)}`;
const SECRET = 'SECRET-do-not-print';
const T = (s: number) => `2026-12-25T10:00:0${s}Z`;

type Over = Record<string, unknown>;
const excursion = (over: Over = {}) => ({ condition: 'fog', observed: 'visibility<40m', ts: T(1), in_odd: false, ...over });
const sim = (over: Over = {}) => ({
  sim_policy_ref: D('1'), sim_env_ref: D('2'), randomization_ref: D('3'), deployment_run_id: 'run:R1', unbound: false, ...over,
});
const handoff = (over: Over = {}) => ({
  direction: 'autonomy_to_human', operator_ref: 'operator:fp:0123456789abcdef', trigger: 'odd_exit', latency_ms: 850, ts: T(1), ...over,
});
const clock = (over: Over = {}) => ({ clock_domain: 'ptp-0', source: 'ptp', offset_ms: 0.25, max_observed_latency_ms: 12, ...over });

const FULL = {
  odd: { odd_ref: D('a'), excursions: [excursion(), excursion({ condition: 'night', observed: 'lux<1', ts: T(2) })], verdict: null },
  sim2real: sim(),
  teleop: [handoff(), handoff({ direction: 'human_to_autonomy', trigger: 'operator_release', ts: T(3) })],
  timing: [clock(), clock({ clock_domain: 'gps/ubx', source: 'gps', offset_ms: undefined, max_observed_latency_ms: 30 })],
};

const run = (block?: unknown, extra: Over = {}) => ({
  run_id: 'R1', capsule_path: '~/runs/R1',
  manifest: block === undefined ? {} : { facets: { embodied: block } },
  ...extra,
});

const ok = (block: unknown) => {
  const view = readEmbodied(run(block));
  if (view.kind !== 'ok') throw new Error(view.kind);
  return view;
};

/** Whether the object, or every entry of the list, is shown. */
function fit(key: 'odd' | 'sim2real' | 'teleop' | 'timing', value: unknown): boolean {
  const view = ok({ [key]: value })[key];
  if (view === null || view === 'unfit') return false;
  if ('rows' in view) return view.rows.length === view.total && view.defects.length === 0;
  if ('excursions' in view) return view.excursions.defects.length === 0;
  return true;
}

async function show(detail: unknown) {
  mock.getRunManifest.mockResolvedValue(detail);
  const view = render(<RunRecordsPanel />);
  fireEvent.change(screen.getByLabelText('ID of the run'), { target: { value: 'R1' } });
  fireEvent.click(screen.getByRole('button', { name: 'Read record' }));
  fireEvent.click(await screen.findByRole('radio', { name: /^Embodied/ }));
  return view;
}

const region = () => screen.getByRole('region', { name: 'Embodied records of run R1' });
const table = (name: string) => screen.getByRole('table', { name });
const bodyRows = (name: string) => within(table(name)).getAllByRole('row').slice(1);
const commandText = (name: string) => screen.getByTestId(`embodied-command-${name}`).textContent;

beforeEach(() => { mock.getRunManifest.mockReset(); });

describe('the stored records', () => {
  it('shows what the four commands print, with one read', async () => {
    await show(run(FULL));
    expect(screen.getByRole('radio', { name: /^Embodied\s*6$/ })).toBeChecked();
    expect(screen.getByTestId('embodied-summary').textContent).toBe(
      'Recorded: an ODD record with 2 excursions, a sim-to-real binding, 2 teleoperation handoffs, timing for 2 clock domains.',
    );
    expect(region().textContent).toContain(BOUNDARY);
    expect(region().textContent).toContain(`Declared ODD (odd_ref): ${D('a').slice(0, 19)}…`);
    expect(bodyRows('Observed excursions')[0].textContent).toContain(`[0] ${T(1)}`);
    expect(bodyRows('Observed excursions')[1].textContent).toContain('night');
    expect(region().textContent).toContain(VERDICT_NULL);
    const binding = table('Sim-to-real binding').textContent;
    expect(binding).toContain('run:R1');
    expect(binding).toContain('false');
    expect(region().textContent).not.toContain(UNBOUND);
    expect(bodyRows('Teleoperation handoffs')[0].textContent).toContain('[0]');
    expect(bodyRows('Teleoperation handoffs')[0].textContent).toContain('operator:fp:0123456789abcdef');
    expect(bodyRows('Teleoperation handoffs')[0].textContent).toContain('850');
    expect(region().textContent).toContain(TELEOP_NOTE);
    expect(bodyRows('Clock domains')[0].textContent).toContain('0.25');
    expect(bodyRows('Clock domains')[1].textContent).toContain('unrecorded');
    expect(region().textContent).toContain(TIMING_NOTE);
    expect(commandText('odd-show')).toBe('nova embodied odd show --capsule ~/runs/R1');
    expect(commandText('sim2real-show')).toBe('nova embodied sim2real show --capsule ~/runs/R1');
    expect(commandText('timing-show')).toBe('nova embodied timing show --capsule ~/runs/R1');
    expect(mock.getRunManifest).toHaveBeenCalledTimes(1);
  });

  it('shows the two verify commands to copy and says that the page checks nothing', async () => {
    await show(run(FULL));
    expect(region().textContent).toContain('This page checks nothing.');
    expect(commandText('trajectory-verify')).toBe('nova embodied trajectory verify --capsule ~/runs/R1');
    expect(commandText('sim2real-verify')).toBe('nova embodied sim2real verify --capsule ~/runs/R1');
  });

  it('keeps a path that needs quoting one word', () => {
    expect(embodiedCommand('odd show', '/tmp/my runs/R1')).toBe("nova embodied odd show --capsule '/tmp/my runs/R1'");
  });

  it('filters the handoffs by direction without another read, with the filter in the command', async () => {
    await show(run(FULL));
    fireEvent.change(screen.getByLabelText('Direction of the handoff'), { target: { value: 'human_to_autonomy' } });
    expect(bodyRows('Teleoperation handoffs')).toHaveLength(1);
    // The position in the record stays the position, as in the command.
    expect(bodyRows('Teleoperation handoffs')[0].textContent).toContain('[1]');
    expect(region().textContent).toContain('teleop handoffs: 2 recorded, 1 shown');
    expect(commandText('teleop-list'))
      .toBe('nova embodied teleop list --capsule ~/runs/R1 --direction human_to_autonomy');
    expect(mock.getRunManifest).toHaveBeenCalledTimes(1);
  });

  it('says which direction has no handoff', async () => {
    await show(run({ teleop: [handoff()] }));
    fireEvent.change(screen.getByLabelText('Direction of the handoff'), { target: { value: 'human_to_autonomy' } });
    expect(region().textContent).toContain('Handoffs in this direction: 0 of 1.');
  });

  it('records a binding with no policy reference as unbound, as the model does', async () => {
    await show(run({ sim2real: sim({ sim_policy_ref: null, randomization_ref: undefined }) }));
    const binding = table('Sim-to-real binding').textContent;
    expect(binding).toContain('(none recorded)');
    expect(binding).toContain('(none declared)');
    expect(bodyRows('Sim-to-real binding')[4].textContent).toContain('true');
    expect(region().textContent).toContain(UNBOUND);
    const unset = ok({ sim2real: { sim_policy_ref: D('1'), sim_env_ref: D('2'), deployment_run_id: 'R1' } }).sim2real;
    expect(unset !== 'unfit' && unset?.unbound).toBe(true);
  });

  it('says that an ODD with no excursion is no finding about staying inside it', async () => {
    await show(run({ odd: { odd_ref: D('a') } }));
    expect(region().textContent).toContain(NO_EXCURSIONS);
    expect(region().textContent).toContain(VERDICT_NULL);
  });

  it('says for each missing record what its command says', async () => {
    await show(run({ teleop: [handoff()] }));
    for (const line of [NO_ODD, NO_SIM2REAL, NO_TIMING]) expect(region().textContent).toContain(line);
    expect(region().textContent).not.toContain(NO_TELEOP);
    expect(region().textContent).not.toContain(VERDICT_NULL);
    expect(screen.getByRole('radio', { name: /^Embodied\s*1$/ })).toBeChecked();
  });

  it('shows an empty state, the four lines and the commands for a run with none of them', async () => {
    await show(run({ sensors: [{ clock_domain: 'ptp-0' }] }));
    expect(screen.getByRole('radio', { name: /^Embodied\s*none$/ })).toBeChecked();
    expect(region().textContent).toContain('This run recorded no operating domain');
    for (const line of [BOUNDARY, NO_ODD, NO_SIM2REAL, NO_TELEOP, NO_TIMING]) expect(region().textContent).toContain(line);
    expect(screen.queryByTestId('embodied-summary')).toBeNull();
    expect(commandText('teleop-list')).toBe('nova embodied teleop list --capsule ~/runs/R1');
  });

  it('reads a run with no facet as none, and a facet that is no mapping as malformed', async () => {
    expect(readEmbodied(run()).kind).toBe('absent');
    expect(readEmbodied(run(null)).kind).toBe('absent');
    await show(run([SECRET]));
    expect(screen.getByRole('radio', { name: /^Embodied\s*unreadable$/ })).toBeChecked();
    expect(screen.getByRole('alert').textContent).toContain('The embodied block of this run is malformed');
    expect(document.body.textContent).not.toContain(SECRET);
  });

  it('draws at most the row limit and says so', async () => {
    const many = Array.from({ length: ROW_LIMIT + 5 }, () => handoff());
    await show(run({ teleop: many }));
    expect(bodyRows('Teleoperation handoffs')).toHaveLength(ROW_LIMIT);
    expect(region().textContent).toContain(`Showing the first ${ROW_LIMIT} of ${ROW_LIMIT + 5}.`);
  });

  it('drops the record when the run id changes', async () => {
    await show(run(FULL));
    fireEvent.change(screen.getByLabelText('ID of the run'), { target: { value: 'R2' } });
    await waitFor(() => expect(screen.queryByTestId('embodied-summary')).toBeNull());
  });
});

describe('a record that does not fit is never printed', () => {
  it('counts an entry by its position and shows nothing from it', async () => {
    await show(run({
      odd: { odd_ref: D('a'), excursions: [excursion(), excursion({ condition: SECRET, in_odd: true })] },
      teleop: [handoff(), handoff({ operator_ref: `${SECRET}@example.org` })],
      timing: [clock(), clock({ clock_domain: 'gps-0', raw_frames: SECRET })],
    }));
    expect(bodyRows('Observed excursions')).toHaveLength(1);
    expect(bodyRows('Teleoperation handoffs')).toHaveLength(1);
    expect(bodyRows('Clock domains')).toHaveLength(1);
    expect(screen.getAllByText('Entry 2 does not fit the record shape and is not shown.')).toHaveLength(3);
    expect(document.body.textContent).not.toContain(SECRET);
  });

  it('shows nothing of an ODD record or a binding that does not fit', async () => {
    await show(run({
      odd: { odd_ref: D('a'), verdict: SECRET, excursions: [excursion({ condition: SECRET })] },
      sim2real: sim({ deployment_run_id: `${SECRET} and prose` }),
    }));
    const alerts = screen.getAllByRole('alert').map((a) => a.textContent);
    expect(alerts).toEqual([
      'The ODD record of this run does not fit the record shape, so nothing from it is shown.',
      'The sim-to-real binding of this run does not fit the record shape, so nothing from it is shown.',
    ]);
    expect(screen.queryByRole('table')).toBeNull();
    expect(screen.getByTestId('embodied-summary').textContent)
      .toBe('Recorded: an ODD record that cannot be read, a sim-to-real binding that cannot be read.');
    expect(document.body.textContent).not.toContain(SECRET);
  });

  it('shows nothing of a list that is no list', async () => {
    await show(run({ teleop: { note: SECRET }, timing: SECRET }));
    expect(screen.getAllByRole('alert')).toHaveLength(2);
    expect(screen.getByRole('radio', { name: /^Embodied\s*2$/ })).toBeChecked();
    expect(document.body.textContent).not.toContain(SECRET);
  });

  it('shows no row of a list whose order or domains the command refuses', async () => {
    await show(run({
      odd: { odd_ref: D('a'), excursions: [excursion({ ts: T(2) }), excursion({ ts: T(1) })] },
      teleop: [handoff({ ts: T(2) }), handoff({ ts: T(1) })],
      timing: [clock(), clock()],
    }));
    expect(screen.queryByRole('table', { name: 'Observed excursions' })).toBeNull();
    expect(screen.queryByRole('table', { name: 'Teleoperation handoffs' })).toBeNull();
    expect(screen.queryByRole('table', { name: 'Clock domains' })).toBeNull();
    expect(region().textContent).toContain('The excursions are not in time order, so none is shown.');
    expect(region().textContent).toContain('The handoffs are not in time order, so none is shown.');
    expect(region().textContent).toContain('A clock domain is recorded twice, so no entry is shown.');
  });

  it('orders instants, not texts, to the microsecond', () => {
    const at = (a: string, b: string) => fit('teleop', [handoff({ ts: a }), handoff({ ts: b })]);
    expect(at('2026-12-25T11:00:00+01:00', '2026-12-25T10:00:00Z')).toBe(true);
    expect(at('2026-12-25T10:00:00.000002Z', '2026-12-25T10:00:00.000001Z')).toBe(false);
    expect(at('2026-12-25T10:00:00-01:00', '2026-12-25T10:30:00Z')).toBe(false);
  });

  it('accepts the timestamps the model accepts and no other', () => {
    const one = (ts: unknown) => fit('teleop', [handoff({ ts })]);
    for (const ts of ['2026-12-25 10:00Z', '20261225T101010,5+0100', '2026-W52-5T10:00:00+00:00', '2028-02-29T00Z']) {
      expect(one(ts), ts).toBe(true);
    }
    for (const ts of ['2026-12-25T10:00:00', '2026-02-29T10:00Z', '2026-13-01T10:00Z', '2026-12-25T24:00Z',
      '2025-W53-1T10:00Z', '2026-12-25', '', 7]) {
      expect(one(ts), String(ts)).toBe(false);
    }
  });

  it('applies the field rules of each model', () => {
    const refused: [Parameters<typeof fit>[0], unknown][] = [
      ['odd', { odd_ref: 'https://example.org/odd' }],
      ['odd', { odd_ref: `${D('a')}\n` }],
      ['odd', { odd_ref: D('a'), excursions: null }],
      ['odd', { odd_ref: D('a'), image: 'x' }],
      ['odd', { odd_ref: D('a'), excursions: [excursion({ condition: '' })] }],
      ['odd', { odd_ref: D('a'), excursions: [excursion({ observed: 'x'.repeat(257) })] }],
      ['odd', { odd_ref: D('a'), excursions: [excursion({ in_odd: 0 })] }],
      ['sim2real', sim({ sim_env_ref: null })],
      ['sim2real', sim({ sim_policy_ref: 'sha256:abc' })],
      ['sim2real', sim({ unbound: 'false' })],
      ['sim2real', sim({ unbound: null })],
      ['sim2real', sim({ deployment_run_id: undefined })],
      ['sim2real', sim({ rawWeights: 'x' })],
      ['teleop', [handoff({ direction: 'sideways' })]],
      ['teleop', [handoff({ operator_ref: 'Jane Doe' })]],
      ['teleop', [handoff({ operator_ref: 'operator:555-123-4567' })]],
      ['teleop', [handoff({ trigger: 'Jane took over' })]],
      ['teleop', [handoff({ latency_ms: -1 })]],
      ['teleop', [handoff({ latency_ms: 86_400_001 })]],
      ['teleop', [handoff({ latency_ms: '5' })]],
      ['teleop', [handoff({ cabinAudio: 'x' })]],
      ['teleop', [handoff({ note: `data:image/png;base64,AAAA` })]],
      ['teleop', [handoff({ note: 'A'.repeat(257) })]],
      ['timing', [clock({ clock_domain: 'my clock' })]],
      ['timing', [clock({ source: 'ntp' })]],
      ['timing', [clock({ offset_ms: 86_400_001 })]],
      ['timing', [clock({ max_observed_latency_ms: undefined })]],
      ['timing', [clock({ 'point-cloud': 1 })]],
    ];
    for (const [key, value] of refused) expect(fit(key, value), JSON.stringify(value)).toBe(false);

    const accepted: [Parameters<typeof fit>[0], unknown][] = [
      ['odd', { odd_ref: D('a'), taxonomy: 'ISO 34503', excursions: [excursion({ in_odd: undefined })] }],
      ['sim2real', sim({ frame_count: 4, audio_stream_digest: D('4') })],
      ['teleop', [handoff({ operator_ref: 'did:example:1234567890', note: 'prose '.repeat(100) })]],
      ['timing', [clock({ offset_ms: null })]],
    ];
    for (const [key, value] of accepted) expect(fit(key, value), JSON.stringify(value)).toBe(true);
  });

  it('reads a key with a long run of underscores in linear time', () => {
    // Quadratic code took 8 s for 60,000; one this long would take minutes.
    const start = performance.now();
    expect(fit('teleop', [handoff({ [`a${'_'.repeat(500_000)}a`]: 'x' })])).toBe(true);
    expect(performance.now() - start).toBeLessThan(2000);
  });

  it('still reads a payload name behind underscores at its ends', () => {
    for (const key of ['__frames__', '_raw', 'image___', '-.payload ']) {
      expect(fit('teleop', [handoff({ [key]: 'x' })]), key).toBe(false);
    }
    expect(fit('teleop', [handoff({ ___: 'x' })])).toBe(true);
  });

  it('prints an excursion whose text holds a credential without the text', async () => {
    const excursions = [
      excursion({ condition: `fog password=${SECRET}` }),
      excursion({ observed: `https://jane:${SECRET}@cam.example/1`, ts: T(2) }),
      excursion({ condition: 'heavy rain, token bucket full', ts: T(3) }),
    ];
    const { odd } = ok({ odd: { odd_ref: D('a'), excursions } });
    if (odd === null || odd === 'unfit') throw new Error('odd');
    expect(odd.excursions.rows.map((e) => [e.condition, e.observed])).toEqual([
      [HIDDEN_SECRET, 'visibility<40m'], ['fog', HIDDEN_SECRET], ['heavy rain, token bucket full', 'visibility<40m'],
    ]);
  });
});
