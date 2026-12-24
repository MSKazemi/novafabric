/**
 * From a recorded replay to the comparison of the run and that replay (issue #269).
 *
 * Pinned here:
 * - A replay the server can compare has one real link to the Diff tab with both runs in it.
 *   It carries the two ids and nothing else: no token, filter or path.
 * - A plain click opens it in the app and marks the entry Back returns to; a modified click,
 *   or no handler, is left to the browser.
 * - Without a comparison the server's reason is shown and there is no link. An older server,
 *   which sends no `comparison`, gives a reason too, and the command stays.
 * - `nova diff` is not offered when there is no replay capsule to give it.
 * - The Diff tab's own command names a replay by its path, not by an id `nova diff` cannot find.
 */
import { fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import ReplayProvenance, { readReplayReturn } from '@/components/replay/ReplayProvenance';
import { cliRef, diffCliCommand } from '@/components/diff/alignedComparison';
import { diffHref, parseDiffPair } from '@/lib/diffUrlState';
import type { RecordedReplay, ReplayabilityView, ReplayComparison } from '@/lib/api';

const DIR = '/home/u/.novafabric/replays/RP1';

function view(comparison: ReplayComparison | null | undefined, overrides: Partial<RecordedReplay> = {}): ReplayabilityView {
  const replay: RecordedReplay = {
    replay_id: 'RP1', replay_dir: DIR, mode: 'mocked', status: 'success', start_time: null, end_time: null,
    exit_code: 0, divergence_reason: null, fidelity: null, counts: {}, calls: [], calls_state: 'absent',
    calls_not_listed: 0, calls_error: null, ...(comparison === undefined ? {} : { comparison }), ...overrides,
  };
  return {
    run_id: 'R1', current: null, current_error: null, recorded: null, recorded_state: 'absent',
    recorded_error: null, dashboard_modes: {}, recorded_replays: [replay], recorded_replays_not_listed: 0,
    recorded_replays_error: null,
  };
}

const AVAILABLE: ReplayComparison = { state: 'available', reason: null };

function show(v: ReplayabilityView, props: { runId?: string; onCompare?: (pair: { a: string; b: string }) => void } = {}) {
  return render(<ReplayProvenance view={v} loading={false} capsuleRef="/runs/R1" runId={props.runId ?? 'R1'} onCompare={props.onCompare} />);
}

beforeEach(() => {
  window.history.replaceState({}, '', '/dashboard/?tab=runs&run=R1&view=replay-modes&q=agent&token=secret');
});
afterEach(() => {
  window.history.replaceState({}, '', '/');
});

describe('the link to the comparison', () => {
  it('is one link that names both runs and carries nothing else', () => {
    show(view(AVAILABLE));
    const link = screen.getByRole('link', { name: /Compare this replay with the recorded run: replay RP1/ });
    const href = new URL(link.getAttribute('href') ?? '', 'http://localhost');
    expect(href.pathname).toBe('/dashboard/');
    expect(Object.fromEntries(href.searchParams)).toEqual({ tab: 'diff', run_a: 'R1', run_b: 'RP1' });
    expect(parseDiffPair(href.search)).toEqual({ a: 'R1', b: 'RP1' });
    expect(link.hasAttribute('tabindex')).toBe(false);
    expect(screen.queryByTestId('replay-compare-reason')).toBeNull();
  });

  it('opens in the app on a plain click, and Back finds the same replay open', () => {
    const onCompare = vi.fn();
    show(view(AVAILABLE), { onCompare });
    expect(fireEvent.click(screen.getByTestId('replay-compare-link'), { button: 0 })).toBe(false);
    expect(onCompare).toHaveBeenCalledTimes(1);
    expect(onCompare).toHaveBeenCalledWith({ a: 'R1', b: 'RP1' });
    expect(readReplayReturn()).toBe(DIR);
  });

  it('leaves a modified click to the browser', () => {
    const onCompare = vi.fn();
    show(view(AVAILABLE), { onCompare });
    const link = screen.getByTestId('replay-compare-link');
    // jsdom does not navigate; the click must only not be taken over.
    expect(fireEvent.click(link, { button: 0, ctrlKey: true })).toBe(true);
    expect(fireEvent.click(link, { button: 0, metaKey: true })).toBe(true);
    expect(onCompare).not.toHaveBeenCalled();
  });

  it('is not made from an id that cannot travel in a link', () => {
    expect(diffHref({ a: '../R1', b: 'RP1' })).toBeNull();
    expect(diffHref({ a: 'R1', b: '' })).toBeNull();
    show(view(AVAILABLE), { runId: '../R1' });
    expect(screen.queryByRole('link')).toBeNull();
    expect(screen.getByTestId('replay-compare-reason')).toHaveTextContent(/cannot be used in a link/);
  });
});

describe('without a comparison to open', () => {
  it.each([
    ['refused', { status: 'aborted' }, 'the replay was refused and kept no replay capsule'],
    ['failed', { status: 'failure' }, 'the replay failed and kept no replay capsule'],
    ['forensic', { mode: 'forensic' }, 'a forensic replay does not run the command again'],
  ])('says why for a %s replay, with no link and no command', (_name, overrides, reason) => {
    show(view({ state: 'no_capsule', reason }, overrides));
    expect(screen.getByTestId('replay-compare-reason')).toHaveTextContent(`No comparison to open: ${reason}.`);
    expect(screen.queryByRole('link')).toBeNull();
    expect(screen.queryByText(/nova diff/)).toBeNull();
  });

  it('keeps the command when only this server cannot open the capsule', () => {
    show(view({ state: 'not_openable', reason: 'this server cannot open the comparison: it is damaged' }));
    expect(screen.getByTestId('replay-compare-reason')).toHaveTextContent(/it is damaged/);
    expect(screen.queryByRole('link')).toBeNull();
    expect(screen.getByText(`nova diff /runs/R1 ${DIR}`)).toBeInTheDocument();
  });

  it.each([
    ['no field', undefined],
    ['null', null],
    ['an unknown state', { state: 'later', reason: null } as unknown as ReplayComparison],
    ['not an object', 'yes' as unknown as ReplayComparison],
  ])('an older or newer server (%s) gets a reason and the command, not a link', (_name, comparison) => {
    show(view(comparison));
    expect(screen.getByTestId('replay-compare-reason')).toHaveTextContent(/this server does not say/);
    expect(screen.queryByRole('link')).toBeNull();
    expect(screen.getByText(`nova diff /runs/R1 ${DIR}`)).toBeInTheDocument();
  });
});

describe('the command beside the comparison', () => {
  it('names a replay by its path and a run by its id', () => {
    const records = { capsule_path: DIR, manifest: { replay_of_run_id: 'R1' } };
    expect(cliRef('RP1', records)).toBe(DIR);
    expect(cliRef('R1', { capsule_path: '/runs/R1', manifest: {} })).toBe('R1');
    expect(cliRef('RP1', null)).toBe('RP1');
    expect(diffCliCommand('R1', cliRef('RP1', { ...records, capsule_path: '~/my replays/RP1' })))
      .toBe("nova diff R1 ~/'my replays/RP1'");
  });
});
