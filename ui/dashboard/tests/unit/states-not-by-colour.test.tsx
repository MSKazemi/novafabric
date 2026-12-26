/**
 * No state is shown by colour alone (WCAG 1.4.1): each one has words, or a mark
 * whose shape differs per state and which has a name (WCAG 1.1.1).
 *
 * `shapeOf` drops every class and paint before comparing, so two marks that
 * differ only in colour count as the same and the test fails.
 */
import { fireEvent, render, screen, within } from '@testing-library/react';
import { ReactFlowProvider } from '@xyflow/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import AgentSwimlane from '@/components/capsule/AgentSwimlane';
import TraceWaterfall from '@/components/capsule/TraceWaterfall';
import EvalSparkline, { type EvalHistoryEntry } from '@/components/dashboard/EvalSparkline';
import EvalTab from '@/components/dashboard/tabs/EvalTab';
import HomeTab, { writeResumeItem } from '@/components/dashboard/tabs/HomeTab';
import RegistryTab from '@/components/dashboard/tabs/RegistryTab';
import { EvalDialog } from '@/components/dashboard/tabs/registry/LifecycleDialogs';
import LineageNodeRenderer from '@/components/lineage/LineageNode';
import RegistryBrowser from '@/components/registry/RegistryBrowser';
import StatusPill from '@/components/ui/primitives/StatusPill';
import { setConnection, type AssetSummary } from '@/lib/api';
import type { AssetRecord } from '@/lib/fixtures';
import { RESUME_KEY } from '@/lib/signOutMemory';
import { ToastProvider } from '@/lib/ToastContext';

function shapeOf(el: Element): string {
  const copy = el.cloneNode(true) as Element;
  for (const n of [copy, ...copy.querySelectorAll('*')]) {
    for (const a of ['class', 'style', 'fill', 'stroke', 'aria-label', 'title']) n.removeAttribute(a);
  }
  return copy.innerHTML;
}

const allDiffer = (shapes: string[]) => expect(new Set(shapes).size).toBe(shapes.length);

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });

function serve(routes: Record<string, unknown>) {
  setConnection('tok', 'http://127.0.0.1:4321');
  vi.stubGlobal('fetch', vi.fn(async (url: string) => json(routes[new URL(url).pathname] ?? {})));
}

afterEach(() => {
  vi.unstubAllGlobals();
  localStorage.clear();
});

describe('status mark (run list, Events, Integrity)', () => {
  it('has a different shape for success, failure, pending and unknown', () => {
    render(<>{['success', 'failed', 'running', null].map((s) => <StatusPill key={String(s)} status={s} variant="dot" />)}</>);
    const marks = screen.getAllByRole('img');
    expect(marks.map((m) => m.getAttribute('aria-label')))
      .toEqual(['Status: success', 'Status: failed', 'Status: running', 'Status: unknown']);
    allDiffer(marks.map(shapeOf));
  });
});

describe('registry list', () => {
  const asset = (name: string, over: Partial<AssetRecord>): AssetRecord => ({
    name, version: '1.0.0', asset_type: 'prompt', status: 'development', description: '', spec: {}, ...over,
  });

  it('says each asset\'s status in words', () => {
    render(<RegistryBrowser assets={[asset('one', { status: 'promoted' }), asset('two', {})]} evalResults={[]} />);
    expect(within(screen.getByRole('button', { name: /^one/ })).getByText('promoted')).toBeInTheDocument();
    expect(within(screen.getByRole('button', { name: /^two/ })).getByText('development')).toBeInTheDocument();
  });

  it('says the status the server recorded, not the nearest of two groups', async () => {
    serve({
      '/api/assets': {
        count: 1, total: 1, has_more: false, limit: 50, offset: 0,
        assets: [{ id: 'a-1', name: 'my-agent', version: '1.0.0', asset_type: 'agent', status: 'staging' }],
      },
      '/api/runs/suggest-register': { suggestions: [] },
    });
    render(<RegistryTab onFlash={() => {}} refreshTick={0} />);
    const row = await screen.findByRole('button', { name: /^my-agent@1\.0\.0/ });
    expect(row).toHaveTextContent('staging');
    expect(row).not.toHaveTextContent('development');
  });
});

const HISTORY: EvalHistoryEntry[] = [
  { eval_id: 'e2', suite_name: 'safety', passed: false, score: 0.4, run_at: '2026-12-02T00:00:00Z' },
  { eval_id: 'e1', suite_name: 'safety', passed: true, score: 0.9, run_at: '2026-12-01T00:00:00Z' },
];

describe('eval history', () => {
  it('marks a failed run in the trend with a cross, and counts both in the name', () => {
    render(<EvalSparkline history={HISTORY} />);
    const chart = screen.getByRole('img', { name: 'Eval trend sparkline: 1 passed, 1 failed' });
    expect(chart.querySelectorAll('[data-mark="failed"]')).toHaveLength(1);
  });

  it('writes pass or fail under each bar of the eval dialog', () => {
    render(
      <EvalDialog
        target={{ id: 'a-1', name: 'm', version: '1' } as unknown as AssetSummary}
        history={HISTORY} historyLoading={false} busy={false} onConfirm={() => {}} onCancel={() => {}}
      />,
    );
    expect(screen.getByText('pass')).toBeInTheDocument();
    expect(screen.getByText('fail')).toBeInTheDocument();
  });

  it('says which metrics of an eval run passed and which failed', async () => {
    serve({
      '/api/eval/suites': { suites: [{ suite_id: 'smoke', version: null, oci_digest: null, entry_point: 'x' }] },
      '/api/eval/run': {
        ok: true,
        result: {
          suite_id: 'smoke', passed: false,
          metrics: [
            { name: 'a', value: 0.9, unit: 'ratio', threshold: 0.8, passed: true },
            { name: 'b', value: 0.3, unit: 'ratio', threshold: 0.8, passed: false },
          ],
        },
      },
    });
    render(<ToastProvider><EvalTab /></ToastProvider>);
    const suite = (await screen.findByRole('option', { name: 'smoke' })).closest('select')!;
    fireEvent.change(screen.getAllByPlaceholderText('01JABC…')[0], { target: { value: 'R1' } });
    fireEvent.change(suite, { target: { value: 'smoke' } });
    fireEvent.click(screen.getByRole('button', { name: 'Run eval' }));
    expect(await screen.findByText(/^0\.9 ratio/)).toHaveTextContent('passed');
    expect(screen.getByText(/^0\.3 ratio/)).toHaveTextContent('failed');
  });

  it('says which compared change is significant', async () => {
    serve({
      '/api/eval/suites': { suites: [] },
      '/api/eval/compare': {
        ok: true, regression_detected: true, summary: 'Regression detected',
        metrics: [
          { name: 'a', baseline_value: 1, candidate_value: 0.5, delta: -0.5, relative_delta: -0.5, p_value: 0.01, significant: true },
          { name: 'b', baseline_value: 1, candidate_value: 0.9, delta: -0.1, relative_delta: -0.1, p_value: 0.4, significant: false },
        ],
      },
    });
    render(<ToastProvider><EvalTab /></ToastProvider>);
    fireEvent.change(screen.getByLabelText('Baseline results JSON'), { target: { value: '{}' } });
    fireEvent.change(screen.getByLabelText('Candidate results JSON'), { target: { value: '{}' } });
    fireEvent.click(screen.getByRole('button', { name: 'Compare' }));
    expect(await screen.findByText(/p=0\.010/)).toHaveTextContent('significant');
    expect(screen.getByText(/p=0\.400/)).not.toHaveTextContent('significant');
  });
});

describe('trace views', () => {
  const T = (ms: number) => new Date(Date.parse('2026-12-01T10:00:00Z') + ms).toISOString();
  const tools = [
    { tool_call_id: 'T1', tool_name: 'read_file', started_at: T(0), duration_ms: 100, status: 'success' },
    { tool_call_id: 'T2', tool_name: 'send_email', started_at: T(200), duration_ms: 100, status: 'error' },
    { tool_call_id: 'T3', tool_name: 'no_status', started_at: T(400), duration_ms: 100 },
  ];
  const names = ['ok', 'failed', 'outcome unknown'];

  it('gives each waterfall row a mark with its own shape and name', () => {
    render(<TraceWaterfall trace={[{ span_id: 'S0', name: 'nova.capture', duration_ms: 3000, started_at: T(0) }]} modelCalls={[]} toolCalls={tools} />);
    const marks = ['ok', 'failed', 'unknown'].map((n) => screen.getAllByRole('img', { name: `Outcome: ${n}` })[0]);
    allDiffer(marks.map(shapeOf));
  });

  it('marks failed and unknown swimlane bars, names every bar, and explains the marks', () => {
    render(<AgentSwimlane modelCalls={[]} toolCalls={tools} />);
    for (const [i, n] of names.entries()) {
      expect(screen.getByRole('img', { name: `${tools[i].tool_name}, ${n}` })).toBeInTheDocument();
    }
    const marks = [...document.querySelectorAll('[data-bar-mark]')];
    expect(marks.map((m) => m.getAttribute('data-bar-mark'))).toEqual(['failed', 'unknown']);
    allDiffer(marks.map(shapeOf));
    expect(screen.getByText('unknown')).toBeInTheDocument();
  });
});

describe('lineage node', () => {
  it('has a named mark with a different shape per status', () => {
    const node = (status: string) => ({ data: { kind: 'run', label: status, status } }) as unknown as Parameters<typeof LineageNodeRenderer>[0];
    render(
      <ReactFlowProvider>
        {['success', 'failure', 'development'].map((s) => <LineageNodeRenderer key={s} {...node(s)} />)}
      </ReactFlowProvider>,
    );
    allDiffer(['success', 'failure', 'development'].map((s) => shapeOf(screen.getByRole('img', { name: `Status: ${s}` }))));
  });
});

describe('Home, resume last session', () => {
  it('says that an old entry may be stale', () => {
    serve({});
    writeResumeItem({ tab: 'runs', label: 'Fresh', meta: 'm', icon: 'x' });
    const stored = JSON.parse(localStorage.getItem(RESUME_KEY)!);
    stored.push({ ...stored[0], label: 'Old', ts: '2020-01-01T00:00:00Z' });
    localStorage.setItem(RESUME_KEY, JSON.stringify(stored));
    render(<HomeTab onNavigate={() => {}} />);
    expect(screen.getByRole('button', { name: /Old/ })).toHaveTextContent('may be stale');
    expect(screen.getByRole('button', { name: /Fresh/ })).not.toHaveTextContent('may be stale');
  });
});
