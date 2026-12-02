/**
 * Replay workspace, third slice (issue #269): from a recorded replay's per-call
 * provenance row to the recorded event in the run's Events view.
 *
 * Acceptance criteria pinned here:
 * - A call served from the capsule links to `?tab=runs&run=<run>&view=events&event=<stream>:<id>`:
 *   the replay capsule holds the recorded record itself, so its ID is the source run's.
 * - A live, refused, unmatched or unknown placeholder gets no link (its ID was minted by the
 *   replay and names no recorded event), and says why to a screen reader.
 * - A served row without an ID, or with one a link cannot carry, gets no link.
 * - No run ID, or a malformed one, means no link at all (fail closed).
 * - The link carries stable IDs only: never the token, a prompt or a replay output.
 * - A plain click navigates in the app as a history entry (Back returns) and notifies the
 *   URL-state readers; a modified click is left to the browser.
 * - The link is built from the current query, so a new tab keeps the Runs list filters, and
 *   still drops the connection token.
 * - After the in-app switch, focus moves to the Events view (its "not in this capsule" notice
 *   when shown, else the event list), and never away from something the user focused.
 * - Back reopens the recorded replay entry the link was followed from, not just the newest.
 * - The panel still starts nothing.
 */
import { fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import ReplayProvenance, {
  REPLAY_RETURN_STATE_KEY,
  focusEventsViewWhenShown,
  openRecordedEvent,
  readReplayReturn,
} from '@/components/replay/ReplayProvenance';
import { recordedEventKey } from '@/components/replay/provenance';
import { URL_STATE_CHANGED } from '@/lib/useUrlState';
import type { RecordedReplay, ReplayCallProvenance, ReplayabilityView } from '@/lib/api';

function call(overrides: Partial<ReplayCallProvenance> = {}): ReplayCallProvenance {
  return {
    stream: 'model', provenance: 'served', placeholder: null, call_id: 'm-1', name: 'gpt-4o-mini',
    provider: 'openai', surface: null, mutation_class: null, ...overrides,
  };
}

function replay(calls: ReplayCallProvenance[], overrides: Partial<RecordedReplay> = {}): RecordedReplay {
  return {
    replay_id: 'RP1',
    replay_dir: '/home/u/.novafabric/replays/RP1',
    mode: 'mocked',
    status: 'success',
    start_time: '2026-12-01T10:00:00+00:00',
    end_time: '2026-12-01T10:00:02+00:00',
    exit_code: 0,
    divergence_reason: null,
    fidelity: { verdict: 'diverged', checks: [{ name: 'live_calls', equal: false }] },
    counts: { model_calls_mocked: 1, tool_calls_mocked: 1, model_calls_live: 1 },
    calls,
    calls_state: 'present',
    calls_not_listed: 0,
    calls_error: null,
    ...overrides,
  };
}

function view(replays: RecordedReplay[]): ReplayabilityView {
  return {
    run_id: 'R1', current: null, current_error: null, recorded: null, recorded_state: 'absent',
    recorded_error: null, dashboard_modes: {}, recorded_replays: replays, recorded_replays_not_listed: 0,
    recorded_replays_error: null,
  };
}

const MIXED = [
  call(),
  call({ call_id: 'm-live', provenance: 'live', placeholder: 'live', name: null, provider: 'mistral', surface: 'httpx' }),
  call({ stream: 'tool', call_id: 't-1', name: 'search', provider: null, mutation_class: 'read' }),
  call({ stream: 'tool', call_id: 't-2', provenance: 'refused', placeholder: 'refused', name: 'delete_file', provider: null, surface: 'mcp' }),
  call({ stream: 'tool', call_id: 't-3', provenance: 'unmatched', placeholder: 'unmatched', name: 'write', provider: null }),
  call({ stream: 'tool', call_id: 't-4', provenance: 'unknown', placeholder: 'mystery', name: 'odd', provider: null }),
];

function rows(): HTMLElement[] {
  const table = screen.getByRole('table');
  return within(table).getAllByRole('row').slice(1);
}

describe('recordedEventKey', () => {
  it('keys a served model or tool call by its recorded ID, as the Run Explorer does', () => {
    expect(recordedEventKey(call())).toBe('model:m-1');
    expect(recordedEventKey(call({ stream: 'tool', call_id: 't-1' }))).toBe('tool:t-1');
  });

  it('gives no key to a placeholder: its ID was minted by the replay', () => {
    for (const provenance of ['live', 'refused', 'unmatched', 'unknown'] as const) {
      expect(recordedEventKey(call({ provenance, placeholder: provenance }))).toBeNull();
    }
  });

  it('gives no key to a served row without a usable ID', () => {
    expect(recordedEventKey(call({ call_id: null }))).toBeNull();
    expect(recordedEventKey(call({ call_id: '' }))).toBeNull();
    expect(recordedEventKey(call({ call_id: 'a\u0000b' }))).toBeNull();
    expect(recordedEventKey(call({ call_id: 'x'.repeat(600) }))).toBeNull();
  });

  it('rejects a stream it does not know (a malformed response)', () => {
    expect(recordedEventKey(call({ stream: 'transport' as unknown as 'model' }))).toBeNull();
  });
});

describe('per-call links to the recorded event', () => {
  beforeEach(() => {
    window.history.replaceState({}, '', '/dashboard/?tab=runs&run=R1&view=replay-modes&q=agent');
  });
  afterEach(() => {
    window.history.replaceState({}, '', '/');
  });

  it('links only the served calls, each to its recorded event in the Events view', () => {
    render(<ReplayProvenance view={view([replay(MIXED)])} loading={false} capsuleRef="/caps/R1" runId="R1" />);
    expect(screen.getByRole('columnheader', { name: /recorded event/i })).toBeInTheDocument();
    const links = screen.getAllByTestId('replay-call-event-link');
    expect(links).toHaveLength(2);
    const hrefs = links.map(a => new URL(a.getAttribute('href') ?? '', 'http://x').searchParams);
    expect(hrefs[0].get('tab')).toBe('runs');
    expect(hrefs[0].get('run')).toBe('R1');
    expect(hrefs[0].get('view')).toBe('events');
    expect(hrefs[0].get('event')).toBe('model:m-1');
    expect(hrefs[1].get('event')).toBe('tool:t-1');
    // Each link names the call it opens.
    expect(links[0]).toHaveAccessibleName(/recorded model call 1 \(gpt-4o-mini\)/);
    expect(links[1]).toHaveAccessibleName(/recorded tool call 3 \(search\)/);
  });

  it('says why a placeholder row has no recorded event', () => {
    render(<ReplayProvenance view={view([replay(MIXED)])} loading={false} capsuleRef="" runId="R1" />);
    const r = rows();
    expect(within(r[1]).queryByRole('link')).toBeNull();
    expect(r[1]).toHaveTextContent(/the run never recorded this call/);
    expect(within(r[3]).queryByRole('link')).toBeNull();
    expect(within(r[4]).queryByRole('link')).toBeNull();
    expect(within(r[5]).queryByRole('link')).toBeNull();
  });

  it('says a served row without an ID has nothing to open', () => {
    render(<ReplayProvenance view={view([replay([call({ call_id: null })])])} loading={false} capsuleRef="" runId="R1" />);
    expect(screen.queryByTestId('replay-call-event-link')).toBeNull();
    expect(rows()[0]).toHaveTextContent(/carries no record ID/);
  });

  it('offers no link without a run ID, or with a malformed one', () => {
    const { unmount } = render(<ReplayProvenance view={view([replay(MIXED)])} loading={false} capsuleRef="" />);
    expect(screen.queryByTestId('replay-call-event-link')).toBeNull();
    expect(screen.queryByRole('columnheader', { name: /recorded event/i })).toBeNull();
    unmount();
    render(<ReplayProvenance view={view([replay(MIXED)])} loading={false} capsuleRef="" runId="../R1" />);
    expect(screen.queryByTestId('replay-call-event-link')).toBeNull();
  });

  it('never puts a token, prompt or replay output into the link', () => {
    window.history.replaceState({}, '', '/dashboard/?tab=runs&run=R1&view=replay-modes&token=secret');
    render(<ReplayProvenance view={view([replay(MIXED)])} loading={false} capsuleRef="" runId="R1" />);
    for (const a of screen.getAllByTestId('replay-call-event-link')) {
      const href = a.getAttribute('href') ?? '';
      expect(href).not.toMatch(/token|secret|replays\/RP1|prompt/);
    }
  });

  it('a plain click opens the Events view in the app as a history entry', () => {
    const notified = vi.fn();
    window.addEventListener(URL_STATE_CHANGED, notified);
    const push = vi.spyOn(window.history, 'pushState');
    try {
      render(<ReplayProvenance view={view([replay(MIXED)])} loading={false} capsuleRef="" runId="R1" />);
      const link = screen.getAllByTestId('replay-call-event-link')[1];
      const notPrevented = fireEvent.click(link, { button: 0 });
      expect(notPrevented).toBe(false);
      expect(push).toHaveBeenCalledTimes(1);
      expect(notified).toHaveBeenCalledTimes(1);
      const params = new URLSearchParams(window.location.search);
      expect(params.get('view')).toBe('events');
      expect(params.get('event')).toBe('tool:t-1');
      expect(params.get('run')).toBe('R1');
      // The Runs list filters of the destination tab are kept.
      expect(params.get('q')).toBe('agent');
    } finally {
      push.mockRestore();
      window.removeEventListener(URL_STATE_CHANGED, notified);
    }
  });

  it('a modified click is left to the browser', () => {
    const push = vi.spyOn(window.history, 'pushState');
    try {
      render(<ReplayProvenance view={view([replay(MIXED)])} loading={false} capsuleRef="" runId="R1" />);
      const link = screen.getAllByTestId('replay-call-event-link')[0];
      fireEvent.click(link, { button: 0, ctrlKey: true });
      expect(push).not.toHaveBeenCalled();
      expect(new URLSearchParams(window.location.search).get('view')).toBe('replay-modes');
    } finally {
      push.mockRestore();
    }
  });

  it('openRecordedEvent changes nothing for an unusable run ID', () => {
    const push = vi.spyOn(window.history, 'pushState');
    try {
      expect(openRecordedEvent('a/b', 'model:m-1')).toBe(false);
      expect(push).not.toHaveBeenCalled();
    } finally {
      push.mockRestore();
    }
  });

  it('has no control that starts a replay', () => {
    render(<ReplayProvenance view={view([replay(MIXED)])} loading={false} capsuleRef="/caps/R1" runId="R1" />);
    expect(screen.queryAllByRole('button').every(b => b.tagName === 'SUMMARY')).toBe(true);
    expect(document.querySelectorAll('button')).toHaveLength(0);
  });

  it('builds the link from the current query: filters kept, token dropped', () => {
    window.history.replaceState({}, '', '/dashboard/?tab=runs&run=R1&view=replay-modes&q=agent&status=failed&token=secret');
    render(<ReplayProvenance view={view([replay(MIXED)])} loading={false} capsuleRef="" runId="R1" />);
    const href = screen.getAllByTestId('replay-call-event-link')[0].getAttribute('href') ?? '';
    expect(href.startsWith('/dashboard/?')).toBe(true);
    const params = new URL(href, 'http://x').searchParams;
    expect(params.get('q')).toBe('agent');
    expect(params.get('status')).toBe('failed');
    expect(params.get('view')).toBe('events');
    expect(params.get('event')).toBe('model:m-1');
    expect(params.has('token')).toBe(false);
  });
});

describe('focus after opening the recorded event (WCAG 2.4.3)', () => {
  function eventsList(withMissing = false): { list: HTMLElement; missing: HTMLElement | null } {
    const host = document.createElement('div');
    host.setAttribute('data-testid', 'fake-events-view');
    let missing: HTMLElement | null = null;
    if (withMissing) {
      missing = document.createElement('p');
      missing.setAttribute('role', 'status');
      missing.setAttribute('data-testid', 'event-missing');
      missing.textContent = 'Event model:m-1 is not in this run\'s capsule.';
      host.appendChild(missing);
    }
    const list = document.createElement('ul');
    list.setAttribute('role', 'listbox');
    list.setAttribute('aria-label', 'Run events in recorded order');
    list.tabIndex = 0;
    const option = document.createElement('li');
    option.setAttribute('role', 'option');
    option.setAttribute('aria-selected', 'true');
    option.scrollIntoView = vi.fn();
    list.appendChild(option);
    host.appendChild(list);
    document.body.appendChild(host);
    return { list, missing };
  }

  beforeEach(() => {
    vi.useFakeTimers();
    window.history.replaceState({}, '', '/dashboard/?tab=runs&run=R1&view=events&event=model:m-1');
  });
  afterEach(() => {
    vi.useRealTimers();
    document.querySelectorAll('[data-testid="fake-events-view"]').forEach(n => n.remove());
    window.history.replaceState({}, '', '/');
  });

  it('focuses the event list once the Events view renders, with the linked event in view', () => {
    focusEventsViewWhenShown();
    vi.advanceTimersByTime(50);
    expect(document.activeElement).toBe(document.body);
    const { list } = eventsList();
    vi.advanceTimersByTime(50);
    expect(document.activeElement).toBe(list);
    expect((list.firstChild as HTMLElement).scrollIntoView).toHaveBeenCalledWith({ block: 'nearest' });
  });

  it('focuses the "not in this capsule" notice when the Events view shows one', () => {
    const { missing } = eventsList(true);
    focusEventsViewWhenShown();
    vi.advanceTimersByTime(20);
    expect(document.activeElement).toBe(missing);
    expect(missing?.getAttribute('tabindex')).toBe('-1');
  });

  it('keeps waiting while the clicked link still holds focus', () => {
    const link = document.createElement('a');
    link.href = '#';
    document.body.appendChild(link);
    link.focus();
    focusEventsViewWhenShown(link);
    vi.advanceTimersByTime(20);
    const { list } = eventsList();
    vi.advanceTimersByTime(20);
    expect(document.activeElement).toBe(list);
    link.remove();
  });

  it('never takes focus from something the user focused', () => {
    const input = document.createElement('input');
    document.body.appendChild(input);
    focusEventsViewWhenShown();
    input.focus();
    eventsList();
    vi.advanceTimersByTime(100);
    expect(document.activeElement).toBe(input);
    input.remove();
  });

  it('stops without moving focus when the Events view is not shown', () => {
    window.history.replaceState({}, '', '/dashboard/?tab=runs&run=R1&view=inspect');
    eventsList();
    focusEventsViewWhenShown();
    vi.advanceTimersByTime(100);
    expect(document.activeElement).toBe(document.body);
  });

  it('gives up after a bounded wait', () => {
    focusEventsViewWhenShown(null, 3, 10);
    vi.advanceTimersByTime(100);
    const { list } = eventsList();
    vi.advanceTimersByTime(100);
    expect(document.activeElement).not.toBe(list);
  });
});

describe('Back reopens the replay entry the link was followed from', () => {
  const OLDER = replay(MIXED, { replay_id: 'RP0', replay_dir: '/home/u/.novafabric/replays/RP0' });
  const NEWER = replay(MIXED);

  afterEach(() => {
    window.history.replaceState({}, '', '/');
  });

  it('records the entry in history state before navigating', () => {
    window.history.replaceState({ other: 1 }, '', '/dashboard/?tab=runs&run=R1&view=replay-modes');
    render(<ReplayProvenance view={view([NEWER, OLDER])} loading={false} capsuleRef="" runId="R1" />);
    const replace = vi.spyOn(window.history, 'replaceState');
    try {
      const older = screen.getAllByRole('listitem').find(li => li.textContent?.includes('RP0')) as HTMLElement;
      // Open the older entry, then follow its first served call.
      (older.querySelector('details') as HTMLDetailsElement).open = true;
      fireEvent.click(within(older).getAllByTestId('replay-call-event-link')[0], { button: 0 });
      expect(replace).toHaveBeenCalledWith(
        { other: 1, [REPLAY_RETURN_STATE_KEY]: '/home/u/.novafabric/replays/RP0' },
        '',
        expect.stringContaining('view=replay-modes'),
      );
    } finally {
      replace.mockRestore();
    }
  });

  it('opens the recorded entry (not the newest) when the workspace is shown again', () => {
    window.history.replaceState(
      { [REPLAY_RETURN_STATE_KEY]: '/home/u/.novafabric/replays/RP0' }, '', '/dashboard/?tab=runs&run=R1&view=replay-modes',
    );
    expect(readReplayReturn()).toBe('/home/u/.novafabric/replays/RP0');
    const { container } = render(<ReplayProvenance view={view([NEWER, OLDER])} loading={false} capsuleRef="" runId="R1" />);
    const details = container.querySelectorAll('details');
    expect(details[0].open).toBe(false);
    expect(details[1].open).toBe(true);
  });

  it('falls back to the newest entry when the recorded one is not listed', () => {
    window.history.replaceState(
      { [REPLAY_RETURN_STATE_KEY]: '/gone/RPX' }, '', '/dashboard/?tab=runs&run=R1&view=replay-modes',
    );
    const { container } = render(<ReplayProvenance view={view([NEWER, OLDER])} loading={false} capsuleRef="" runId="R1" />);
    const details = container.querySelectorAll('details');
    expect(details[0].open).toBe(true);
    expect(details[1].open).toBe(false);
  });

  it('ignores a malformed history state', () => {
    window.history.replaceState({ [REPLAY_RETURN_STATE_KEY]: 42 }, '', '/dashboard/');
    expect(readReplayReturn()).toBeNull();
    window.history.replaceState(null, '', '/dashboard/');
    expect(readReplayReturn()).toBeNull();
  });
});
