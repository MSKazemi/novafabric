/**
 * Diff → Drift: did behaviour change between runs, and what changed? The server computes no
 * drift, so every `nova drift` step is a line to copy, complete before it can be copied. What the
 * screen reads is the drift alerts the server has recorded; no record is never "no drift".
 */
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import type { CapabilityState } from '@/lib/featureGate';

const capability = vi.hoisted(() => ({ state: { state: 'available' } as unknown }));
const alertsRecent = vi.hoisted(() => vi.fn());
const listRuns = vi.hoisted(() => vi.fn());

vi.mock('@/lib/featureGate', async (orig) => ({
  ...(await orig<typeof import('@/lib/featureGate')>()),
  useCapabilityState: () => capability.state as CapabilityState,
}));
vi.mock('@/lib/api', async (orig) => {
  const real = await orig<typeof import('@/lib/api')>();
  return { ...real, api: { ...real.api, alertsRecent, listRuns } };
});

import { COMMANDS } from '@/components/dashboard/commands/commandRegistry';
import DriftView from '@/components/dashboard/tabs/diff/DriftView';
import DiffTab from '@/components/dashboard/tabs/DiffTab';
import { navPaletteCommands } from '@/components/dashboard/paletteCommands';
import { ServeApiError, type AlertRow } from '@/lib/api';
import { driftAlerts, lowScoreSteps, pairSteps, periodSteps } from '@/lib/driftView';
import { NAV_GROUPS } from '@/lib/tabRegistry';

const row = (over: Partial<AlertRow> = {}): AlertRow => ({
  id: 'a1', timestamp: '2026-12-25T10:00:00Z', event_type: 'ops.drift.detected', severity: 'warning',
  subject: 'drift:behavioral:cost', outcome: 'delivered', endpoint_id: 'ops', attempts: 1, ...over,
});

const feed = (alerts: AlertRow[], over: Record<string, unknown> = {}) => ({
  alerts, total: alerts.length, truncated: false, alerting_configured: true, ...over,
});

const PAIR = { baseline: 'run-b', candidate: 'run-c', capsules: './capsules', threshold: '0.2' };
const PERIOD = {
  dimension: 'cost', score: '', statistic: 'psi' as const, baselineSince: '30d', baselineUntil: '7d',
  since: '7d', until: '', threshold: '0.2', capsules: './capsules',
};
const LOW = { metric: 'pass-rate', threshold: '0.8', since: '', until: '', capsules: './capsules' };

const params = () => new URLSearchParams(window.location.search);

beforeEach(() => {
  capability.state = { state: 'available' };
  alertsRecent.mockReset().mockResolvedValue(feed([]));
  listRuns.mockReset().mockResolvedValue([]);
  window.history.replaceState({}, '', '/dashboard?tab=diff&sub=drift');
});
afterEach(() => { cleanup(); window.sessionStorage.clear(); });

describe('the command lines', () => {
  it('builds the comparison of two runs and the search for what changed', () => {
    const steps = pairSteps(PAIR);
    expect(steps.measure.map((s) => s.line)).toEqual([
      'nova drift collect --capsules ./capsules --emit fingerprint --run run-c --baseline-run run-b --threshold 0.2 --json > fingerprint.json',
      'nova drift fingerprint fingerprint.json',
    ]);
    expect(steps.cause.map((s) => s.line)).toEqual([
      'nova drift collect --emit root-cause --run run-c --baseline-run run-b --json > root-cause.json',
      'nova drift root-cause root-cause.json',
    ]);
    expect([...steps.measure, ...steps.cause].flatMap((s) => s.missing)).toEqual([]);
  });

  it('builds the comparison of two periods', () => {
    expect(periodSteps(PERIOD).map((s) => s.line)).toEqual([
      'nova drift collect --capsules ./capsules --emit detect --dimension cost --baseline 30d..7d --window 7d.. --statistic psi --threshold 0.2 --json > drift.json',
      'nova drift detect drift.json',
    ]);
    const score = periodSteps({ ...PERIOD, dimension: 'score', score: 'pass-rate', statistic: 'ks' });
    expect(score[0].line).toContain('--dimension score:pass-rate ');
    expect(score[0].line).toContain('--statistic ks ');
  });

  it('builds the low-score scan, with a period only when one is given', () => {
    expect(lowScoreSteps(LOW).map((s) => s.line)).toEqual([
      'nova drift collect --capsules ./capsules --emit silent-failure --quality-metric pass-rate --threshold 0.8 --json > runs.json',
      'nova drift silent-failure runs.json',
    ]);
    expect(lowScoreSteps({ ...LOW, since: '7d' })[0].line).toContain('--capsules ./capsules --window 7d.. --emit');
  });

  it('quotes a value and shows a gap for each one that is not there', () => {
    const hostile = pairSteps({ ...PAIR, candidate: "x'; rm -rf ~", capsules: '~/my runs' });
    expect(hostile.measure[0].line).toContain(`--run 'x'\\''; rm -rf ~' `);
    expect(hostile.measure[0].line).toContain(`--capsules ~/'my runs' `);
    const empty = pairSteps({ baseline: '', candidate: '', capsules: '', threshold: 'high' });
    expect(empty.measure[0].line).toBe(
      "nova drift collect --capsules '<capsule_dir>' --emit fingerprint --run '<candidate_run_id>' --baseline-run '<baseline_run_id>' --threshold '<threshold>' --json > fingerprint.json",
    );
    expect(empty.measure[0].missing).toEqual(['Candidate run', 'Baseline run', 'Capsule directory', 'Threshold (a number)']);
    expect(empty.cause[0].missing).toEqual(['Candidate run', 'Baseline run']);
    // The second step reads the file of the first: it has no value of its own.
    expect(empty.measure[1].missing).toEqual([]);
  });

  it('wants a bound for both periods and a name for a score', () => {
    const [collect] = periodSteps({ ...PERIOD, baselineSince: '', baselineUntil: '', since: '', dimension: 'score' });
    expect(collect.missing).toEqual(['Score name', 'Baseline period', 'Later period']);
    expect(collect.line).not.toContain('--window ..');
  });

  it('uses only options that the command has', () => {
    const steps = [
      ...pairSteps(PAIR).measure, ...pairSteps(PAIR).cause, ...periodSteps(PERIOD), ...lowScoreSteps({ ...LOW, since: '1d' }),
    ];
    for (const { line } of steps) {
      const command = line.split(' ').slice(0, 3).join(' ');
      const known = COMMANDS.find((c) => c.name === command);
      expect(known, command).toBeDefined();
      const flags = new Set(known!.fields.map((f) => f.flag).filter(Boolean));
      for (const used of line.match(/--[a-z-]+/g) ?? []) {
        if (used !== '--json') expect(flags, `${command} ${used}`).toContain(used);
      }
    }
  });
});

describe('the recorded drift alerts', () => {
  it('keeps the drift alerts and reads what drifted from the subject', () => {
    const rows = [
      row(), row({ id: 'a2', subject: 'drift:output:score:pass-rate', outcome: 'failed' }),
      row({ id: 'a3', event_type: 'ops.seal.verify_failed', subject: 'capsule:x' }),
      row({ id: 'a4', subject: 'something else' }),
    ];
    expect(driftAlerts(rows).map((a) => [a.id, a.family, a.metric])).toEqual([
      ['a1', 'behavioral', 'cost'], ['a2', 'output', 'score:pass-rate'], ['a4', null, 'something else'],
    ]);
  });

  it('shows a recorded drift as that, in words', async () => {
    alertsRecent.mockResolvedValue(feed([row(), row({ id: 'x', event_type: 'ops.backup.failed' })]));
    render(<DriftView />);
    const list = await screen.findByRole('list', { name: 'Recorded drift alerts' });
    expect(within(list).getAllByRole('listitem')).toHaveLength(1);
    expect(list.textContent).toContain('Drift recorded');
    expect(list.textContent).toContain('cost');
    expect(list.textContent).toContain('2026-12-25T10:00:00Z');
  });

  it.each([
    ['all read and alerting on', feed([]), 'No drift alert is recorded.'],
    ['alerting off', feed([], { alerting_configured: false }), 'This server has no alert endpoint'],
    ['older alerts not read', feed([], { truncated: true }), 'Older alerts were not read'],
  ])('with none (%s) never says there is no drift', async (_name, answer, words) => {
    alertsRecent.mockResolvedValue(answer);
    render(<DriftView />);
    const box = await screen.findByTestId('drift-recorded');
    await waitFor(() => expect(box.textContent).toContain(words));
    expect(box.textContent).toContain('does not mean that nothing drifted');
  });

  it.each([
    ['the server cut the read', { truncated: true }],
    ['the page is full', { total: 200 }],
  ])('shows a part as a part, with the shared notice (%s)', async (_name, over) => {
    alertsRecent.mockResolvedValue(feed([row()], over));
    render(<DriftView />);
    const notice = await screen.findByTestId('drift-part');
    expect(notice.textContent).toBe('Older alerts were not read. There may be more.');
  });

  it('says that log lines were skipped, with or without a drift alert', async () => {
    alertsRecent.mockResolvedValue(feed([], { unreadable_lines: 3 }));
    render(<DriftView />);
    expect((await screen.findByTestId('drift-skipped')).textContent).toBe(
      'Partial: 3 lines of the alert logs could not be read, so a drift alert may be missing.',
    );
    const box = screen.getByTestId('drift-recorded');
    expect(box.textContent).toContain('No drift alert among the alerts that were read.');
    expect(box.textContent).not.toContain('No drift alert is recorded.');
    expect(screen.queryByTestId('drift-part')).toBeNull();
  });

  it('shows no part notice when every alert was read', async () => {
    alertsRecent.mockResolvedValue(feed([row()]));
    render(<DriftView />);
    await screen.findByRole('list', { name: 'Recorded drift alerts' });
    expect(screen.queryByTestId('drift-part')).toBeNull();
  });

  it('says that it is reading before the answer, and claims nothing', () => {
    alertsRecent.mockReturnValue(new Promise(() => {}));
    render(<DriftView />);
    const box = screen.getByTestId('drift-recorded');
    expect(within(box).getByRole('status').textContent).toBe('Loading…');
    expect(box.textContent).not.toContain('No drift alert');
  });

  it('shows a failed read and a refused one as that, never as none', async () => {
    alertsRecent.mockRejectedValueOnce(new ServeApiError(503, 'reading the events log failed'));
    render(<DriftView />);
    expect((await screen.findByRole('alert')).textContent).toContain('reading the events log failed');
    expect(screen.queryByText(/No drift alert is recorded/)).toBeNull();
    cleanup();
    alertsRecent.mockRejectedValueOnce(new ServeApiError(403, 'token lacks read'));
    render(<DriftView />);
    expect((await screen.findByRole('alert')).textContent).toContain('token lacks read');
  });

  it('reads nothing on a server without alerts and keeps the steps', () => {
    capability.state = { state: 'not-served' };
    render(<DriftView />);
    expect(screen.getByTestId('feature-unavailable')).toBeTruthy();
    expect(alertsRecent).not.toHaveBeenCalled();
    expect(screen.getByRole('heading', { name: 'Measure drift' })).toBeTruthy();
  });

  it('reads again when asked', async () => {
    render(<DriftView />);
    await screen.findByText(/No drift alert is recorded/);
    alertsRecent.mockResolvedValue(feed([row()]));
    fireEvent.click(screen.getByRole('button', { name: 'Check again' }));
    expect(await screen.findByRole('list', { name: 'Recorded drift alerts' })).toBeTruthy();
  });
});

const type = (label: string, value: string) =>
  fireEvent.change(screen.getByLabelText(label), { target: { value } });
const copyButtons = () => screen.queryAllByRole('button', { name: /^Copy nova drift/ });

describe('the steps', () => {
  it('says that the server does not compute drift', () => {
    render(<DriftView />);
    expect(screen.getByText(/This server does not compute drift/)).toBeTruthy();
  });

  it('offers a copy of a line only when it is complete', () => {
    render(<DriftView />);
    // The two lines that read a file have no value of their own.
    expect(copyButtons().map((b) => b.getAttribute('aria-label'))).toEqual([
      'Copy nova drift fingerprint fingerprint.json', 'Copy nova drift root-cause root-cause.json',
    ]);
    expect(screen.getByText('To copy, fill in: Candidate run, Baseline run.')).toBeTruthy();
    type('Baseline run', 'run-b');
    type('Candidate run', 'run-c');
    expect(copyButtons()).toHaveLength(3);
    type('Capsule directory', './capsules');
    type('Threshold', '0.2');
    expect(copyButtons()).toHaveLength(4);
    expect(screen.queryByText(/To copy, fill in/)).toBeNull();
  });

  it('starts with the two runs of the comparison it was opened from', () => {
    window.history.replaceState({}, '', '/dashboard?tab=diff&sub=drift&run_a=run-1&run_b=run-2');
    render(<DriftView />);
    expect((screen.getByLabelText('Baseline run') as HTMLInputElement).value).toBe('run-1');
    expect((screen.getByLabelText('Candidate run') as HTMLInputElement).value).toBe('run-2');
  });

  it('changes what is compared with the arrow keys', () => {
    render(<DriftView />);
    const group = screen.getByRole('radiogroup', { name: 'What to compare' });
    fireEvent.keyDown(within(group).getByRole('radio', { name: 'Two runs' }), { key: 'ArrowRight' });
    expect(within(group).getByRole('radio', { name: 'Two periods' }).getAttribute('aria-checked')).toBe('true');
    expect(screen.getByLabelText('Metric')).toBeTruthy();
    fireEvent.keyDown(within(group).getByRole('radio', { name: 'Two periods' }), { key: 'ArrowRight' });
    expect(screen.getByLabelText('Score name')).toBeTruthy();
    expect(screen.getByText(/nova drift silent-failure runs\.json/)).toBeTruthy();
  });
});

describe('the way in and out', () => {
  it('has a palette entry that opens it', () => {
    window.history.replaceState({}, '', '/dashboard?tab=home');
    const main = document.body.appendChild(Object.assign(document.createElement('main'), { id: 'main-content', tabIndex: -1 }));
    const open = vi.fn();
    const entry = navPaletteCommands(NAV_GROUPS, open).find((c) => c.id === 'diff:drift')!;
    expect(entry.label).toBe('Diff › Drift');
    entry.run();
    expect(open).toHaveBeenCalledWith('diff');
    expect(params().get('sub')).toBe('drift');
    expect(document.activeElement).toBe(main);
    main.remove();
  });

  it('opens from the Diff view and goes back to it', async () => {
    window.history.replaceState({}, '', '/dashboard?tab=diff');
    render(<DiffTab />);
    fireEvent.click(screen.getByRole('button', { name: 'Check for drift' }));
    expect(params().get('sub')).toBe('drift');
    fireEvent.click(await screen.findByRole('button', { name: 'Back to Diff' }));
    expect(params().get('sub')).toBeNull();
    expect(await screen.findByRole('button', { name: 'Check for drift' })).toBeTruthy();
  });
});
