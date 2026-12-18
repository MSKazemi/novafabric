/** The Storage tab cited `nova collector status`; the CLI has no such command. */
import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

vi.mock('@/lib/api', async (orig) => ({
  ...(await orig<typeof import('@/lib/api')>()),
  api: {
    collectorStatus: async () => { throw new Error('collector read failed'); },
    storageStats: async () => ({ configured: false }),
    storageManifestChain: async () => ({ configured: false, entries: [] }),
  },
}));

import StorageTab from '@/components/dashboard/tabs/StorageTab';

describe('Storage tab commands', () => {
  it('cites no command that does not exist, also beside a failed collector read', async () => {
    const { container } = render(<StorageTab />);
    expect(await screen.findByText('Could not load collector status')).toBeTruthy();
    // The tab's command list is in its help popover.
    fireEvent.click(screen.getByRole('button', { name: 'About Storage & Recovery' }));
    expect(container.textContent).toContain('nova storage validate');
    expect(container.textContent).not.toContain('nova collector status');
  });
});
