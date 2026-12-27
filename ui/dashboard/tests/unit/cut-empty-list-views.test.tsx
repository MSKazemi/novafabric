/**
 * A list the server cut proves nothing about what it left out: with no row to show,
 * GDPR Subject Proof, the signed policies and the agent edge query say the list is
 * partial, never that there is nothing. A complete empty list still says so.
 */
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const subjectProof = vi.fn();
const policyList = vi.fn();
const kgAgentEdges = vi.fn();

vi.mock('@/lib/api', async (orig) => ({
  ...(await orig<typeof import('@/lib/api')>()),
  api: {
    subjectProof: (...a: unknown[]) => subjectProof(...a),
    policyList: (...a: unknown[]) => policyList(...a),
    kgAgentEdges: (...a: unknown[]) => kgAgentEdges(...a),
    policyRecentDecisions: async () => ({ decision_ids: [] }),
    captureLevelGet: () => new Promise(() => {}),
    listAssets: async () => ({ assets: [] }),
    listRuns: async () => ({ runs: [] }),
  },
}));

import SubjectProofPanel from '@/components/dashboard/tabs/compliance/SubjectProofPanel';
import PolicyTab from '@/components/dashboard/tabs/PolicyTab';
import AgentQueryPanel from '@/components/dashboard/tabs/kg/AgentQueryPanel';

beforeEach(() => {
  subjectProof.mockReset();
  policyList.mockReset();
  kgAgentEdges.mockReset();
});

describe('GDPR Subject Proof', () => {
  const NONE = /No redaction records found for this subject/;
  const RECORD = { capsule_id: 'cap-1', field_path: 'prompt', legal_basis: 'art17' };

  async function lookUp(answer: Record<string, unknown>): Promise<void> {
    subjectProof.mockResolvedValue(answer);
    render(<SubjectProofPanel />);
    fireEvent.change(screen.getByLabelText('Data subject identifier'), { target: { value: 'subject-1' } });
    fireEvent.click(screen.getByRole('button', { name: 'Lookup' }));
    await screen.findByRole('button', { name: /Download JSON/ });
  }

  it('a cut list with no record says it is partial', async () => {
    await lookUp({ records: [], truncated: true });
    expect(screen.getByTestId('subject-proof-part')).toHaveTextContent('Partial:');
    expect(screen.queryByText(NONE)).toBeNull();
    expect(screen.queryByText(/0 redaction records/)).toBeNull();
  });

  it('a cut list with records says more exist', async () => {
    await lookUp({ records: [RECORD], truncated: true });
    expect(screen.getByText('1 redaction record — partial list, more exist')).toBeInTheDocument();
    expect(screen.getByText('cap-1')).toBeInTheDocument();
    expect(screen.queryByText(NONE)).toBeNull();
    expect(screen.queryByTestId('subject-proof-part')).toBeNull();
  });

  it('a complete empty list says no record was found', async () => {
    await lookUp({ records: [] });
    expect(screen.getByText(NONE)).toBeInTheDocument();
    expect(screen.queryByTestId('subject-proof-part')).toBeNull();
  });
});

describe('Signed promotion policies', () => {
  const POLICY = { version: 3, namespace: 'team-a', created_at: '2026-01-01T00:00:00Z' };

  async function load(answer: Record<string, unknown>): Promise<void> {
    policyList.mockResolvedValue({
      ok: true, bundle_path: 'bundle', policy_db: 'policy.db',
      rego_files: [{ file: 'authz.rego', size_bytes: 10 }],
      ...answer,
    });
    render(<PolicyTab />);
    fireEvent.click(screen.getByRole('button', { name: 'Load' }));
    await waitFor(() => expect(screen.getByText('authz.rego')).toBeInTheDocument());
  }

  it('a cut list with no policy says it is partial', async () => {
    await load({ signed_policies: [], truncated: true });
    expect(screen.getByTestId('signed-policies-part')).toHaveTextContent('Partial:');
    expect(screen.queryByText('(none)')).toBeNull();
  });

  it('a cut list with policies says more exist', async () => {
    await load({ signed_policies: [POLICY], truncated: true });
    expect(screen.getByText('Signed promotion policies — partial list, more exist')).toBeInTheDocument();
    expect(screen.getByText('team-a')).toBeInTheDocument();
    expect(screen.queryByText('(none)')).toBeNull();
    expect(screen.queryByTestId('signed-policies-part')).toBeNull();
  });

  it('a complete empty list says none', async () => {
    await load({ signed_policies: [] });
    expect(screen.getByText('(none)')).toBeInTheDocument();
    expect(screen.queryByTestId('signed-policies-part')).toBeNull();
  });
});

describe('Agent edge query', () => {
  const NONE = /No (models|tools|MCP servers) recorded for this agent\./;
  const EMPTY = { models: [], tools: [], mcp_servers: [] };

  async function query(answer: Record<string, unknown>): Promise<void> {
    kgAgentEdges.mockResolvedValue(answer);
    render(<AgentQueryPanel runIds={[]} />);
    fireEvent.change(screen.getByRole('combobox', { name: 'Agent ID' }), { target: { value: 'agent-1' } });
    fireEvent.click(screen.getByRole('button', { name: 'Query' }));
    await screen.findByText('mcp_server (via tool)');
  }

  it('a cut answer with no edge says it is partial', async () => {
    await query({ ...EMPTY, truncated: true });
    expect(screen.getByTestId('agent-edges-part')).toHaveTextContent('Partial list —');
    expect(screen.queryByText(NONE)).toBeNull();
    expect(screen.getByText('No models in the part shown.')).toBeInTheDocument();
    expect(screen.getByText('No tools in the part shown.')).toBeInTheDocument();
    expect(screen.getByText('No MCP servers in the part shown.')).toBeInTheDocument();
  });

  it('a cut answer with some edges claims nothing about the empty lists', async () => {
    await query({
      ...EMPTY, truncated: true,
      tools: [{ tool_id: 'search', call_count: 2, verified_count: 1, confidence: 0.5 }],
    });
    expect(screen.getByTestId('agent-edges-part')).toBeInTheDocument();
    expect(screen.getByText('search')).toBeInTheDocument();
    expect(screen.queryByText(NONE)).toBeNull();
    expect(screen.getByText('No models in the part shown.')).toBeInTheDocument();
  });

  it('a complete empty answer says none are recorded', async () => {
    await query(EMPTY);
    expect(screen.getByText('No models recorded for this agent.')).toBeInTheDocument();
    expect(screen.getByText('No tools recorded for this agent.')).toBeInTheDocument();
    expect(screen.getByText('No MCP servers recorded for this agent.')).toBeInTheDocument();
    expect(screen.queryByTestId('agent-edges-part')).toBeNull();
  });
});
