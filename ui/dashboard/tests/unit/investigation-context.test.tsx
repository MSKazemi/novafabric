/**
 * #255 — the shared investigation context: `?run=` (+ `?event=`) read by the Run Explorer,
 * its Evidence (verification) view and the Lineage view. Pins: validation of hand-edited
 * links (malformed IDs are never looked up), URL-safe links (no token), honest lookup
 * failures (unknown / denied run), and keyboard-usable cross-links.
 */
import { act, fireEvent, render, renderHook, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const run = (id: string, status = 'success') => ({
  run_id: id, status, created_at: '2026-11-20T00:00:00Z', finished_at: null, duration_ms: 5,
  exit_code: 0, model_call_count: 0, tool_call_count: 0, mutating_tool_count: 0,
  command: ['python'], novafabric_version: null, capsule_path: `/c/${id}`,
});

const httpError = (status: number, message: string) => Object.assign(new Error(message), { status });

const searchRuns = vi.fn(async () => ({ items: [run('LISTED')], next_cursor: null, total_approx: 1 }));
const getRun = vi.fn(async (id: string) => ({
  run_id: id, capsule_path: `/c/${id}`, manifest: { run_id: id }, trace: [], model_calls: [],
  tool_calls: [], lineage: [], assets: [], inputs: [], outputs: [],
}));

vi.mock('@/lib/api', () => ({
  api: {
    searchRuns: (...a: unknown[]) => searchRuns(...(a as [])),
    filterRuns: async () => ({ items: [], matched: 0 }),
    getRun: (id: string) => getRun(id),
    suggestFilterValues: async () => ({ dimension: '', values: [], truncated: false, since: '', until: '' }),
  },
  FILTER_DIMENSIONS: ['status', 'model'],
  getConnection: () => ({ token: null, base: '' }),
  openManagedRunStream: () => ({ close: () => {} }),
  ServeApiError: class ServeApiError extends Error {},
}));

import {
  InvalidInvestigationContext,
  MAX_RUN_ID_LENGTH,
  applyInvestigation,
  classifyRunLookupError,
  investigationHref,
  parseEventParam,
  parseRunParam,
  readInvestigationContext,
  useInvestigationContext,
} from '@/lib/investigationContext';
import { notifyUrlStateChanged } from '@/lib/useUrlState';
import InvestigationLinks from '@/components/dashboard/InvestigationLinks';
import LineageInvestigationBar, { edgesTouchingRun } from '@/components/dashboard/tabs/lineage/LineageInvestigationBar';
import RunsTab from '@/components/dashboard/tabs/RunsTab';
import type { LineageEdgeRecord } from '@/lib/fixtures';

const edge = (id: string, source: string, target: string): LineageEdgeRecord => ({
  edge_id: id, edge_type: 'consumed', source, target, capsule_run_id: 'r1',
  confidence: 'observed', created_at: '2026-11-20T00:00:00Z', direction: 'source_to_target',
});

describe('parseRunParam / parseEventParam', () => {
  it('accepts a ULID and other printable run IDs', () => {
    expect(parseRunParam('01JABCDEF0123456789XYZABCD')).toEqual({ state: 'valid', runId: '01JABCDEF0123456789XYZABCD' });
    expect(parseRunParam('run-002')).toEqual({ state: 'valid', runId: 'run-002' });
  });

  it('treats an absent or empty param as no run', () => {
    expect(parseRunParam(null)).toEqual({ state: 'none' });
    expect(parseRunParam('')).toEqual({ state: 'none' });
  });

  it.each([
    ['a path traversal', '../../etc/passwd'],
    ['a backslash', 'a\\b'],
    ['a newline', 'run\nother'],
    ['a control character', 'run\u0000'],
    ['surrounding whitespace', ' run-1 '],
    ['dots only', '..'],
    ['an overlong value', 'x'.repeat(MAX_RUN_ID_LENGTH + 1)],
  ])('reports %s as malformed', (_label, raw) => {
    expect(parseRunParam(raw).state).toBe('malformed');
  });

  it('drops an unusable event key instead of passing it on', () => {
    expect(parseEventParam('model_calls:mc-1')).toBe('model_calls:mc-1');
    expect(parseEventParam('trace:#3~1')).toBe('trace:#3~1');
    expect(parseEventParam('bad\nkey')).toBeNull();
    expect(parseEventParam('x'.repeat(600))).toBeNull();
    expect(parseEventParam('')).toBeNull();
  });
});

describe('readInvestigationContext', () => {
  it('reads a valid run and its event', () => {
    expect(readInvestigationContext('?tab=runs&run=R1&event=model_calls%3Amc-1')).toEqual({
      run: { state: 'valid', runId: 'R1' },
      eventKey: 'model_calls:mc-1',
    });
  });

  it('keeps a malformed URL param malformed and drops its event', () => {
    const ctx = readInvestigationContext('?run=..%2F..%2Fsecrets&event=trace%3A%231');
    expect(ctx.run.state).toBe('malformed');
    expect(ctx.eventKey).toBeNull();
  });

  it('ignores an event with no run', () => {
    expect(readInvestigationContext('?event=trace%3A%231')).toEqual({ run: { state: 'none' }, eventKey: null });
  });
});

describe('applyInvestigation / investigationHref', () => {
  it('opens Evidence (verification) on the same run and keeps the event', () => {
    const p = applyInvestigation(
      new URLSearchParams('tab=lineage&lineage_focus=run%3AR1&lineage_depth=3&token=SECRET&run_ids=A,B'),
      'evidence',
      { runId: 'R1', eventKey: 'model_calls:mc-1' },
    );
    expect(p.get('tab')).toBe('runs');
    expect(p.get('run')).toBe('R1');
    expect(p.get('view')).toBe('integrity');
    expect(p.get('event')).toBe('model_calls:mc-1');
    for (const gone of ['token', 'run_ids', 'lineage_focus', 'lineage_depth']) expect(p.has(gone)).toBe(false);
  });

  it('opens the Lineage view scoped to the run node', () => {
    const p = applyInvestigation(new URLSearchParams(), 'lineage', { runId: 'R1' });
    expect(p.get('tab')).toBe('lineage');
    expect(p.get('run')).toBe('R1');
    expect(p.get('lineage_focus')).toBe('run:R1');
  });

  it('opens the Evidence screen on the run alone: an event of it is not carried along', () => {
    const p = applyInvestigation(
      new URLSearchParams('tab=evidence&view=events&event=trace%3A%231&lineage_focus=run%3AR1&token=SECRET'),
      'run-evidence',
      { runId: 'R1', eventKey: 'trace:#1' },
    );
    expect(p.toString()).toBe('tab=evidence&run=R1');
  });

  it('opens a comparison with the run as A, and B left to choose', () => {
    const p = applyInvestigation(
      new URLSearchParams('tab=diff&run=R1&view=events&event=trace%3A%231&run_b=OTHER&run_ids=A,B'),
      'compare',
      { runId: 'R1', eventKey: 'trace:#1' },
    );
    expect(p.toString()).toBe('tab=diff&run_a=R1');
  });

  it('starts a plain run investigation at Inspect with no stale view or event', () => {
    const p = applyInvestigation(new URLSearchParams('tab=runs&run=OLD&view=replay-modes&event=trace%3A%231&status=failure'), 'run', { runId: 'NEW' });
    expect(p.get('run')).toBe('NEW');
    expect(p.has('view')).toBe(false);
    expect(p.has('event')).toBe(false);
    // The Runs list's own filters are kept.
    expect(p.get('status')).toBe('failure');
  });

  it('fails closed on an invalid run ID', () => {
    expect(() => applyInvestigation(new URLSearchParams(), 'evidence', { runId: 'a/b' })).toThrow(InvalidInvestigationContext);
    expect(() => applyInvestigation(new URLSearchParams(), 'run', { runId: '' })).toThrow(InvalidInvestigationContext);
  });

  it('builds a link from stable IDs only, never the token in the address bar', () => {
    window.history.replaceState({}, '', '/dashboard/?tab=runs&run=R1&token=SECRET');
    const href = investigationHref('lineage', { runId: 'R1', eventKey: 'trace:#2' });
    expect(href.startsWith('/dashboard/?')).toBe(true);
    expect(href).not.toContain('SECRET');
    expect(href).not.toContain('token');
    const p = new URLSearchParams(href.split('?')[1]);
    expect(Object.fromEntries(p)).toEqual({ tab: 'lineage', run: 'R1', event: 'trace:#2', lineage_focus: 'run:R1' });
  });
});

describe('classifyRunLookupError', () => {
  it('names an unknown run, a refusal and anything else for what they are', () => {
    expect(classifyRunLookupError(httpError(404, 'run not found')).kind).toBe('not-found');
    expect(classifyRunLookupError(httpError(403, 'access denied')).kind).toBe('denied');
    expect(classifyRunLookupError(httpError(401, 'session expired')).kind).toBe('denied');
    expect(classifyRunLookupError(httpError(500, 'boom'))).toEqual({ kind: 'unavailable', status: 500, detail: 'boom' });
    expect(classifyRunLookupError(new Error('network down'))).toEqual({ kind: 'unavailable', status: null, detail: 'network down' });
  });
});

describe('useInvestigationContext', () => {
  beforeEach(() => { window.history.replaceState({}, '', '/dashboard/'); });

  it('follows in-app navigation and browser Back/Forward', () => {
    window.history.replaceState({}, '', '/dashboard/?tab=runs&run=A');
    const { result } = renderHook(() => useInvestigationContext());
    expect(result.current.run).toEqual({ state: 'valid', runId: 'A' });

    act(() => {
      window.history.replaceState({}, '', '/dashboard/?tab=lineage&run=B&event=trace%3A%231');
      notifyUrlStateChanged();
    });
    expect(result.current).toEqual({ run: { state: 'valid', runId: 'B' }, eventKey: 'trace:#1' });

    act(() => {
      window.history.replaceState({}, '', '/dashboard/?tab=lineage');
      window.dispatchEvent(new PopStateEvent('popstate'));
    });
    expect(result.current.run).toEqual({ state: 'none' });
  });
});

describe('InvestigationLinks', () => {
  beforeEach(() => { window.history.replaceState({}, '', '/dashboard/'); });

  it('renders real links, marks the current view and stays in the app on a plain click', () => {
    const onOpen = vi.fn();
    render(
      <InvestigationLinks runId="R1" eventKey="trace:#1" targets={['run', 'evidence', 'lineage']} current="lineage" onOpen={onOpen} />,
    );
    const nav = screen.getByRole('navigation', { name: 'Investigation context' });
    expect(nav).toHaveTextContent('Investigating run R1');
    expect(nav).toHaveTextContent('event trace:#1');
    expect(screen.getByText('Lineage graph')).toHaveAttribute('aria-current', 'page');

    const evidence = screen.getByRole('link', { name: 'Evidence (verification)' });
    expect(evidence.getAttribute('href')).toContain('view=integrity');
    expect(evidence.getAttribute('href')).toContain('run=R1');
    fireEvent.click(evidence);
    expect(onOpen).toHaveBeenCalledWith('evidence', { runId: 'R1', eventKey: 'trace:#1' });
  });

  it('leaves a modified click (new tab) to the browser', () => {
    const onOpen = vi.fn();
    render(<InvestigationLinks runId="R1" targets={['run']} onOpen={onOpen} />);
    fireEvent.click(screen.getByRole('link', { name: 'Run' }), { ctrlKey: true });
    expect(onOpen).not.toHaveBeenCalled();
  });

  it('renders nothing for an ID that cannot name a run', () => {
    const { container } = render(<InvestigationLinks runId="a/b" targets={['run']} />);
    expect(container).toBeEmptyDOMElement();
  });
});

describe('LineageInvestigationBar', () => {
  const edges = [edge('e1', 'run:R1', 'asset:a@1'), edge('e2', 'run:R2', 'asset:a@1')];

  it('counts only loaded edges whose endpoint is the run node', () => {
    expect(edgesTouchingRun(edges, 'R1')).toBe(1);
    expect(edgesTouchingRun(edges, 'R9')).toBe(0);
  });

  it('links back to the same run and event', () => {
    window.history.replaceState({}, '', '/dashboard/?tab=lineage&run=R1&event=trace%3A%231&lineage_focus=run%3AR1');
    const onInvestigate = vi.fn();
    render(<LineageInvestigationBar edges={edges} truncated={false} onInvestigate={onInvestigate} />);
    expect(screen.getByTestId('lineage-investigation-coverage')).toHaveTextContent('1 loaded edge touches this run.');
    fireEvent.click(screen.getByRole('link', { name: 'Events' }));
    expect(onInvestigate).toHaveBeenCalledWith('events', { runId: 'R1', eventKey: 'trace:#1' });
  });

  it('says that the graph is of the whole run, not of the selected event', () => {
    window.history.replaceState({}, '', '/dashboard/?tab=lineage&run=R1&event=trace%3A%231&lineage_focus=run%3AR1');
    const view = render(<LineageInvestigationBar edges={edges} truncated={false} />);
    expect(screen.getByTestId('lineage-investigation-event')).toHaveTextContent(
      'Lineage records runs, assets and files, not single events: these edges are of the whole run, '
      + 'and show nothing about what the selected event used or caused.',
    );
    view.unmount();

    window.history.replaceState({}, '', '/dashboard/?tab=lineage&run=R1');
    render(<LineageInvestigationBar edges={edges} truncated={false} />);
    expect(screen.queryByTestId('lineage-investigation-event')).toBeNull();
  });

  it('says an unknown run has no loaded edges, and that older edges were not loaded', () => {
    window.history.replaceState({}, '', '/dashboard/?tab=lineage&run=NOPE');
    render(<LineageInvestigationBar edges={edges} truncated />);
    expect(screen.getByTestId('lineage-investigation-coverage')).toHaveTextContent('No loaded edge touches this run — older edges were not loaded');
    // No event in the URL: no Events link.
    expect(screen.queryByRole('link', { name: 'Events' })).toBeNull();
  });

  it('reports a malformed URL param and offers no links', () => {
    window.history.replaceState({}, '', '/dashboard/?tab=lineage&run=a%2Fb');
    render(<LineageInvestigationBar edges={edges} truncated={false} />);
    expect(screen.getByRole('status')).toHaveTextContent('not a valid run ID');
    expect(screen.queryByRole('link')).toBeNull();
  });

  it('renders nothing without a run in the URL', () => {
    window.history.replaceState({}, '', '/dashboard/?tab=lineage');
    const { container } = render(<LineageInvestigationBar edges={edges} truncated={false} />);
    expect(container).toBeEmptyDOMElement();
  });
});

/** The inspector's failure message, which must sit inside a role=alert container. */
async function inspectorAlert(text: RegExp): Promise<HTMLElement> {
  const el = await screen.findByText(text);
  const alert = el.closest('[role="alert"]');
  expect(alert).not.toBeNull();
  return alert as HTMLElement;
}

describe('RunsTab with a shared ?run=', () => {
  beforeEach(() => { vi.clearAllMocks(); });

  it('offers the Evidence screen and a comparison of the open run', async () => {
    window.history.replaceState({}, '', '/dashboard/?tab=runs&run=DEEP');
    const onInvestigate = vi.fn();
    render(<RunsTab onFlash={() => {}} refreshTick={0} onInvestigate={onInvestigate} />);
    const evidence = await screen.findByRole('link', { name: 'Evidence of this run' });
    expect(evidence.getAttribute('href')).toMatch(/\?tab=evidence&run=DEEP$/);
    const compare = screen.getByRole('link', { name: 'Compare with another run' });
    expect(compare.getAttribute('href')).toMatch(/\?tab=diff&run_a=DEEP$/);
    fireEvent.click(evidence);
    fireEvent.click(compare);
    expect(onInvestigate.mock.calls).toEqual([
      ['run-evidence', { runId: 'DEEP', eventKey: null }],
      ['compare', { runId: 'DEEP', eventKey: null }],
    ]);
  });

  it('opens the run and offers the Lineage view on the same run', async () => {
    window.history.replaceState({}, '', '/dashboard/?tab=runs&run=DEEP&view=integrity');
    const onInvestigate = vi.fn();
    render(<RunsTab onFlash={() => {}} refreshTick={0} onInvestigate={onInvestigate} />);
    const link = await screen.findByRole('link', { name: /Lineage graph/ });
    expect(getRun).toHaveBeenCalledWith('DEEP');
    fireEvent.click(link);
    expect(onInvestigate).toHaveBeenCalledWith('lineage', { runId: 'DEEP', eventKey: null });
  });

  it('says an unknown run ID is not in the store', async () => {
    getRun.mockRejectedValueOnce(httpError(404, 'run not found'));
    window.history.replaceState({}, '', '/dashboard/?tab=runs&run=GONE');
    render(<RunsTab onFlash={() => {}} refreshTick={0} />);
    const alert = await inspectorAlert(/no run with this ID is in the store/);
    expect(alert).toHaveTextContent(/Could not load run detail.*no run with this ID is in the store/);
    expect(screen.queryByRole('navigation', { name: 'Investigation context' })).toBeNull();
  });

  it('says a refused run is refused, not missing', async () => {
    getRun.mockRejectedValueOnce(httpError(403, 'access denied'));
    window.history.replaceState({}, '', '/dashboard/?tab=runs&run=HIDDEN');
    render(<RunsTab onFlash={() => {}} refreshTick={0} />);
    expect(await inspectorAlert(/the server refused access to this run/)).toHaveTextContent(/^Refused: run detail.*access denied/);
  });

  it('never sends a malformed URL param to the server', async () => {
    window.history.replaceState({}, '', '/dashboard/?tab=runs&run=..%2F..%2Fsecrets');
    render(<RunsTab onFlash={() => {}} refreshTick={0} />);
    expect(await inspectorAlert(/is not a valid run ID/)).toHaveTextContent('nothing was requested');
    await waitFor(() => expect(searchRuns).toHaveBeenCalled());
    expect(getRun).not.toHaveBeenCalled();
  });
});
