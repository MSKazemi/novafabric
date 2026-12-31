/**
 * A command the console shows has to act on the data the console shows. The CLI's own
 * default for these stores is under the current directory, so the command names the
 * server's place, or leaves a gap for it.
 */
import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

vi.mock('@/lib/api', async (orig) => ({
  ...(await orig<typeof import('@/lib/api')>()),
  api: {
    kgEntityQueueStats: () => Promise.resolve({ pending: 1, approved: 0, rejected: 0 }),
    kgEntityQueueList: () => Promise.resolve({
      items: [{ item_id: 'q7', alias: 'gpt4', entity_type: 'model', suggested_canonical: 'openai/gpt-4' }],
    }),
  },
}));

import KGAliasPanel from '@/components/dashboard/tabs/kg/KGAliasPanel';
import EntityQueuePanel from '@/components/dashboard/tabs/kg/EntityQueuePanel';
import KGIngestAllPanel from '@/components/dashboard/tabs/kg/KGIngestAllPanel';
import AgentQueryPanel from '@/components/dashboard/tabs/kg/AgentQueryPanel';

const NOTE = /<capsule_dir> is the server's capsule directory/;
const shown = (start: string) =>
  screen.getByText((_, el) => !!el && el.childElementCount === 0 && !!el.textContent?.startsWith(start)).textContent;

describe('knowledge-graph commands name the server stores', () => {
  it('alias register', () => {
    render(<KGAliasPanel />);
    expect(shown('nova kg alias register')).toContain("--alias-db '<capsule_dir>/.nova/kg/alias.db'");
    expect(screen.getByText(NOTE)).toBeInTheDocument();
  });

  it('entity queue approve and reject', async () => {
    render(<EntityQueuePanel />);
    fireEvent.click(screen.getByRole('button', { name: 'Refresh' }));
    for (const name of [/approve/i, /reject/i]) {
      const button = await screen.findByRole('button', { name });
      expect(button.title).toContain("--queue-db '<capsule_dir>/.nova/kg/review_queue.db'");
      expect(button.title).toMatch(NOTE);
    }
  });

  it('re-ingest all', () => {
    render(<KGIngestAllPanel onDone={() => {}} />);
    const line = shown('nova kg ingest --all --');
    expect(line).toContain("--capsule-dir '<capsule_dir>'");
    expect(line).toContain("--path '<capsule_dir>/.nova/kg/nova_kg.kuzu'");
    expect(screen.getByText(NOTE)).toBeInTheDocument();
  });

  it('agent query', () => {
    render(<AgentQueryPanel runIds={[]} />);
    expect(shown('nova kg query')).toContain("--path '<capsule_dir>/.nova/kg/nova_kg.kuzu'");
    expect(screen.getByText(NOTE)).toBeInTheDocument();
  });

  // The server's own NOVA_KG_* variables move the stores, so the path shown is the default.
  it('says when the server keeps the stores elsewhere', () => {
    render(<KGIngestAllPanel onDone={() => {}} />);
    expect(screen.getByText(NOTE).textContent).toContain('unless NOVA_KG_* is set on the server');
  });
});
