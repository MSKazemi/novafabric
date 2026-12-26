/**
 * A failed read is shown as an error, never as an empty result or a success:
 * the Registry suggestion panels (the server answers 422/503 for damaged data),
 * and the knowledge-graph agent query, alias list and entity review queue.
 */
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';

import RegistryTab from '@/components/dashboard/tabs/RegistryTab';
import AgentQueryPanel from '@/components/dashboard/tabs/kg/AgentQueryPanel';
import EntityQueuePanel from '@/components/dashboard/tabs/kg/EntityQueuePanel';
import KGAliasPanel from '@/components/dashboard/tabs/kg/KGAliasPanel';
import { api, setConnection } from '@/lib/api';

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });

/** An empty registry whose suggestion read answers with `suggest()`. */
function registry(suggest: () => Response) {
  setConnection('tok', 'http://127.0.0.1:4321');
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string) => {
      const path = new URL(url).pathname;
      if (path === '/api/assets') {
        return json({ count: 0, total: 0, has_more: false, limit: 50, offset: 0, assets: [] });
      }
      if (path === '/api/runs/suggest-register') return suggest();
      return json({});
    }),
  );
  return render(<RegistryTab onFlash={() => {}} refreshTick={0} />);
}

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const NOTHING_FOUND = /No unregistered assets detected/;

describe('Registry suggestions', () => {
  it.each([422, 503])('a %i answer is an error, not "nothing to register"', async (status) => {
    registry(() => json({ detail: 'a recent capsule is damaged' }, status));
    const alerts = await screen.findAllByRole('alert');
    expect(alerts[0]).toHaveTextContent('a recent capsule is damaged');
    expect(screen.queryByText(NOTHING_FOUND)).toBeNull();
    expect(screen.queryByText(/Scanning/)).toBeNull();
  });

  it('a successful empty read says nothing is unregistered', async () => {
    registry(() => json({ suggestions: [], total_capsules_analyzed: 0 }));
    expect(await screen.findByText(NOTHING_FOUND)).toBeInTheDocument();
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it('a successful refresh clears the error', async () => {
    let failing = true;
    registry(() => (failing ? json({ detail: 'damaged' }, 422) : json({ suggestions: [] })));
    await screen.findAllByRole('alert');
    failing = false;
    await userEvent.click(screen.getByRole('button', { name: /refresh/ }));
    expect(await screen.findByText(NOTHING_FOUND)).toBeInTheDocument();
    expect(screen.queryByRole('alert')).toBeNull();
  });
});

describe('KG agent query', () => {
  const query = async () => {
    render(<AgentQueryPanel runIds={[]} />);
    await userEvent.type(screen.getByRole('combobox', { name: 'Agent ID' }), 'agent-1');
    expect(screen.queryByText('No models recorded for this agent.')).toBeNull();
    await userEvent.click(screen.getByRole('button', { name: 'Query' }));
  };

  it('a failed query shows the error and no "none recorded"', async () => {
    vi.spyOn(api, 'kgAgentEdges').mockRejectedValue(new Error('store is damaged'));
    await query();
    expect(await screen.findByText('store is damaged')).toBeInTheDocument();
    expect(screen.queryByText('No models recorded for this agent.')).toBeNull();
  });

  it('a successful empty query says none are recorded', async () => {
    vi.spyOn(api, 'kgAgentEdges').mockResolvedValue({ models: [], tools: [], mcp_servers: [] } as never);
    await query();
    expect(await screen.findByText('No models recorded for this agent.')).toBeInTheDocument();
  });
});

describe('KG alias list', () => {
  it('a failed list shows the error and drops the earlier empty result', async () => {
    vi.spyOn(api, 'kgAliasList')
      .mockResolvedValueOnce({ aliases: [] } as never)
      .mockRejectedValueOnce(new Error('store is damaged'));
    render(<KGAliasPanel />);
    await userEvent.click(screen.getByRole('button', { name: 'List' }));
    expect(await screen.findByText('No aliases found. Register one below.')).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: 'List' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('store is damaged');
    expect(screen.queryByText('No aliases found. Register one below.')).toBeNull();
  });
});

describe('KG entity review queue', () => {
  it('a failed reload shows the error and no "no pending items"', async () => {
    vi.spyOn(api, 'kgEntityQueueStats').mockResolvedValue({ ok: true, pending: 0, approved: 0, rejected: 0 });
    vi.spyOn(api, 'kgEntityQueueList')
      .mockResolvedValueOnce({ items: [] } as never)
      .mockRejectedValueOnce(new Error('queue is damaged'));
    render(<EntityQueuePanel />);
    await userEvent.click(screen.getByRole('button', { name: 'Refresh' }));
    expect(await screen.findByText('No pending items in the entity review queue.')).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: 'Refresh' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('queue is damaged');
    expect(screen.queryByText('No pending items in the entity review queue.')).toBeNull();
  });
});
