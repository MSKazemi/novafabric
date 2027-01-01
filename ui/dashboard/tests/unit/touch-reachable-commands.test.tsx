/** A command named in a button's tooltip is also on screen, where a touch user can read it (#283). */
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

vi.mock('@/lib/api', async (orig) => ({
  ...(await orig<typeof import('@/lib/api')>()),
  api: new Proxy({}, {
    get: (_, name) => () => {
      if (name === 'kgEntityQueueList') return Promise.resolve({ items: [{ item_id: 'q-1', alias: 'a', entity_type: 'model' }] });
      if (name === 'kgEntityQueueStats') return Promise.resolve({ ok: true, pending: 1, approved: 0, rejected: 0 });
      return new Promise(() => {});
    },
  }),
}));

import EntityQueuePanel from '@/components/dashboard/tabs/kg/EntityQueuePanel';

afterEach(cleanup);

describe('the entity queue', () => {
  it('keeps the command lines behind a button a finger can press', async () => {
    render(<EntityQueuePanel />);
    fireEvent.click(screen.getByRole('button', { name: 'Refresh' }));
    const toggle = await screen.findByRole('button', { name: 'In a terminal' });
    expect(screen.queryByText(/CLI equivalent \(/)).toBeNull();
    fireEvent.click(toggle);
    expect(toggle.getAttribute('aria-expanded')).toBe('true');
    expect(screen.getAllByText(/CLI equivalent \((approve|reject)\)/)).toHaveLength(2);
  });
});
