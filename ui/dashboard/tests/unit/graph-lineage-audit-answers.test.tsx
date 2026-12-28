/**
 * The graph query, lineage query and audit views against the server's real answers:
 * agent edge rows carry no `verified_count` and are objects, a cut lineage answer is
 * not the whole one, and a page of the audit log can be empty with older entries left.
 */
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const mocks = vi.hoisted(() => ({
  kgAgentEdges: vi.fn(),
  kgQuery: vi.fn(),
  provenance: vi.fn(),
  blastRadius: vi.fn(),
  replayChain: vi.fn(),
  timeTravelLineage: vi.fn(),
  audit: vi.fn(),
}));

vi.mock('@/lib/api', async (orig) => ({
  ...(await orig<typeof import('@/lib/api')>()),
  api: {
    ...mocks,
    edges: async () => ({ edges: [], count: 0, total: 0, truncated: false }),
    listAssets: async () => ({ assets: [] }),
  },
}));
vi.mock('@/components/dashboard/tabs/lineage/LineageExplorer', () => ({ default: () => null }));
vi.mock('@/components/dashboard/tabs/lineage/LineageInvestigationBar', () => ({ default: () => null }));

import AgentQueryPanel from '@/components/dashboard/tabs/kg/AgentQueryPanel';
import KGQueryPanel from '@/components/dashboard/tabs/kg/KGQueryPanel';
import LineageTab from '@/components/dashboard/tabs/LineageTab';
import AuditTab from '@/components/dashboard/tabs/AuditTab';
import { ServeApiError } from '@/lib/api';

// The rows of `kg/store.py` query_agent_models and query_agent_tools.
const MODEL = { model_id: 'gpt-4o-mini', provider: 'openai', call_count: 3, confidence: 0.5 };
const TOOL = { tool_id: 'search', tool_name: 'search', call_count: 2, confidence: 1 };

beforeEach(() => {
  Object.values(mocks).forEach((m) => m.mockReset());
});

describe('Agent edge query', () => {
  it('shows model and tool rows as the server sends them', async () => {
    mocks.kgAgentEdges.mockResolvedValue({ agent_id: 'agent-1', models: [MODEL], tools: [TOOL], mcp_servers: [] });
    render(<AgentQueryPanel runIds={[]} />);
    fireEvent.change(screen.getByRole('combobox', { name: 'Agent ID' }), { target: { value: 'agent-1' } });
    fireEvent.click(screen.getByRole('button', { name: 'Query' }));
    expect(await screen.findByText('gpt-4o-mini')).toBeInTheDocument();
    expect(screen.getByText('search')).toBeInTheDocument();
    expect(screen.getByText('0.50')).toBeInTheDocument();
    expect(screen.queryByText('verified')).toBeNull();
  });
});

describe('KG Agent Query', () => {
  async function query(answer: Record<string, unknown>): Promise<HTMLElement> {
    mocks.kgQuery.mockResolvedValue(answer);
    const { container } = render(<KGQueryPanel />);
    fireEvent.change(screen.getByLabelText('Agent ID'), { target: { value: 'agent-1' } });
    fireEvent.click(screen.getByRole('button', { name: 'Query' }));
    await waitFor(() => expect(screen.getByRole('button', { name: 'Query' })).not.toBeDisabled());
    return container;
  }
  const answer = (over: Record<string, unknown> = {}) => ({ ok: true, agent_id: 'agent-1', models: [MODEL], tools: [TOOL], ...over });

  it('names the models and tools, not the row objects', async () => {
    const container = await query(answer());
    expect(screen.getByText('Models: gpt-4o-mini')).toBeInTheDocument();
    expect(screen.getByText('Tools: search')).toBeInTheDocument();
    expect(container).not.toHaveTextContent('[object Object]');
    expect(screen.queryByTestId('kg-query-part')).toBeNull();
  });

  it('a cut answer says it is partial, and its empty list stays complete', async () => {
    await query(answer({ models: [], truncated: true }));
    expect(screen.getByTestId('kg-query-part')).toHaveTextContent('Partial:');
    expect(screen.getByText('Models: (none)')).toBeInTheDocument();
  });

  it('says there is no graph yet when the server gives no reason', async () => {
    await query({ ok: false, agent_id: 'agent-1', models: [], tools: [] });
    expect(screen.getByText(/No knowledge graph yet/)).toBeInTheDocument();
  });
});

describe('Lineage Query', () => {
  const NODE = { node_id: 'n1', kind: 'asset', ref: 'base@1' };
  const PLACEHOLDER = {
    'Provenance (ancestors)': 'asset-name@version or run_id',
    'Blast Radius (descendants)': 'asset-name@version or node_id',
    'Replay Chain': 'original run_id',
    'Time-Travel': 'asset-name@version or run_id',
  };

  async function query(mode: keyof typeof PLACEHOLDER): Promise<void> {
    render(<LineageTab refreshTick={0} />);
    fireEvent.click(await screen.findByText(/query provenance/));
    fireEvent.click(screen.getByRole('button', { name: mode }));
    const input = screen.getByPlaceholderText(PLACEHOLDER[mode]);
    fireEvent.change(input, { target: { value: 'run-1' } });
    if (mode === 'Time-Travel') {
      fireEvent.change(screen.getByLabelText('Time-travel point in time'), { target: { value: '2026-12-02T00:00' } });
    }
    fireEvent.keyDown(input, { key: 'Enter' });
  }
  const provenance = (over: Record<string, unknown>) =>
    ({ ref: 'run-1', depth: 5, known: true, ancestors: [NODE], truncated: false, nodes_truncated: false, ...over });

  it('a whole answer is counted as it is', async () => {
    mocks.provenance.mockResolvedValue(provenance({}));
    await query('Provenance (ancestors)');
    expect(await screen.findByText(/^1 ancestor for/)).toBeInTheDocument();
    expect(screen.queryByTestId('lineage-query-part')).toBeNull();
  });

  it('an answer cut by depth is not counted as whole', async () => {
    mocks.provenance.mockResolvedValue(provenance({ truncated: true }));
    await query('Provenance (ancestors)');
    expect(await screen.findByText(/^at least 1 ancestor for/)).toBeInTheDocument();
    expect(screen.getByTestId('lineage-query-part')).toHaveTextContent('there are more beyond depth 5. Raise the max depth');
  });

  it('at the greatest depth it does not ask for a greater one', async () => {
    mocks.provenance.mockResolvedValue(provenance({ depth: 20, truncated: true }));
    await query('Provenance (ancestors)');
    const part = await screen.findByTestId('lineage-query-part');
    expect(part).toHaveTextContent('beyond depth 20');
    expect(part).not.toHaveTextContent('Raise');
  });

  it('an answer cut by the row limit says a greater depth does not help', async () => {
    mocks.blastRadius.mockResolvedValue({ ref: 'run-1', depth: 5, known: true, descendants: [NODE], truncated: true, nodes_truncated: true });
    await query('Blast Radius (descendants)');
    expect(await screen.findByText(/^at least 1 descendant for/)).toBeInTheDocument();
    expect(screen.getByTestId('lineage-query-part')).toHaveTextContent('row limit');
  });

  it('a cut replay chain says the chain goes on', async () => {
    mocks.replayChain.mockResolvedValue({ run_id: 'run-1', known: true, chain: [NODE], truncated: true });
    await query('Replay Chain');
    expect(await screen.findByText(/^at least 1 replay for/)).toBeInTheDocument();
    expect(screen.getByTestId('lineage-query-part')).toHaveTextContent('the chain goes on');
  });

  it('a cut time-travel answer is not counted as whole', async () => {
    mocks.timeTravelLineage.mockResolvedValue({
      ref: 'run-1', at: '', depth: 5, supported: true, known: true, truncated: true,
      ancestors: [{ edge_id: 'e1', edge_type: 'produced_by', source_ref: 'out.txt', target_ref: 'run-1' }],
    });
    await query('Time-Travel');
    expect(await screen.findByText(/^at least 1 edge at/)).toBeInTheDocument();
    expect(screen.getByTestId('lineage-query-part')).toBeInTheDocument();
  });

  it('a cut answer with no row does not say none were found', async () => {
    mocks.provenance.mockResolvedValue(provenance({ ancestors: [], truncated: true }));
    await query('Provenance (ancestors)');
    expect(await screen.findByTestId('lineage-query-part')).toBeInTheDocument();
    expect(screen.queryByText('No ancestors found.')).toBeNull();
    expect(screen.queryByText(/at least 0/)).toBeNull();
  });

  it('a whole empty answer says none were found', async () => {
    mocks.provenance.mockResolvedValue(provenance({ ancestors: [] }));
    await query('Provenance (ancestors)');
    expect(await screen.findByText('No ancestors found.')).toBeInTheDocument();
    expect(screen.queryByTestId('lineage-query-part')).toBeNull();
  });
});

describe('Audit log read in part', () => {
  const NONE_YET = 'No audit entries yet.';
  const NO_MATCH = 'No entries match the current filter.';
  const ENTRY = { audit_id: 'a1', action: 'register_asset', result: 'ok', ts: '2026-12-01T00:00:00Z', actor_token_fp: 'fp' };
  const page = (entries: unknown[], next_cursor: number | null) => ({ entries, next_cursor, count: entries.length });
  const search = () => fireEvent.change(
    screen.getByLabelText('Search audit entries by action or CLI equivalent'), { target: { value: 'nothing-like-this' } },
  );

  it('an empty page with older entries left is partial, not an empty log', async () => {
    mocks.audit.mockResolvedValue(page([], 40));
    const onCountChange = vi.fn();
    const { container } = render(<AuditTab refreshTick={0} onCountChange={onCountChange} />);
    expect(await screen.findByTestId('audit-part')).toHaveTextContent('older entries were not read');
    expect(screen.queryByText(NONE_YET)).toBeNull();
    expect(container).toHaveTextContent('0 audit entries loaded');
    expect(onCountChange).toHaveBeenLastCalledWith(undefined);
    expect(screen.getByRole('button', { name: 'Load more' })).toBeInTheDocument();
  });

  it('a failed reload does not turn that page into an empty log', async () => {
    mocks.audit.mockResolvedValueOnce(page([], 40)).mockRejectedValue(new ServeApiError(503, 'the server is busy'));
    render(<AuditTab refreshTick={0} />);
    await screen.findByTestId('audit-part');
    fireEvent.click(screen.getByRole('button', { name: 'refresh' }));
    expect(await screen.findByText(/the server is busy/)).toBeInTheDocument();
    expect(screen.getByTestId('audit-part')).toBeInTheDocument();
    expect(screen.queryByText(NONE_YET)).toBeNull();
  });

  it('a whole empty log says there are no entries yet', async () => {
    mocks.audit.mockResolvedValue(page([], null));
    const onCountChange = vi.fn();
    render(<AuditTab refreshTick={0} onCountChange={onCountChange} />);
    expect(await screen.findByText(NONE_YET)).toBeInTheDocument();
    expect(screen.queryByTestId('audit-part')).toBeNull();
    expect(onCountChange).toHaveBeenLastCalledWith(0);
  });

  it('a filter with older entries not loaded does not say none match', async () => {
    mocks.audit.mockResolvedValue(page([ENTRY], 40));
    render(<AuditTab refreshTick={0} />);
    await waitFor(() => expect(screen.getByRole('button', { name: 'Load more' })).toBeInTheDocument());
    search();
    expect(screen.getByTestId('audit-part')).toHaveTextContent('older entries were not searched');
    expect(screen.queryByText(NO_MATCH)).toBeNull();
  });

  it('a filter over the whole log says none match', async () => {
    mocks.audit.mockResolvedValue(page([ENTRY], null));
    const { container } = render(<AuditTab refreshTick={0} />);
    await waitFor(() => expect(container).toHaveTextContent('1 audit entry · newest first'));
    search();
    expect(screen.getByText(NO_MATCH)).toBeInTheDocument();
    expect(screen.queryByTestId('audit-part')).toBeNull();
  });
});
