/**
 * The manifest chain of the object store, on the Storage tab and the Infra card: entries with
 * their tenant, and "no entries" only when a chain was read and is empty. The stats card says
 * which store each of its lines is about.
 */
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const storageStats = vi.fn();
const storageManifestChain = vi.fn();

vi.mock('@/lib/api', async (orig) => ({
  ...(await orig<typeof import('@/lib/api')>()),
  api: {
    collectorStatus: async () => ({ detected: false }),
    storageStats: () => storageStats(),
    storageManifestChain: () => storageManifestChain(),
  },
}));

import { ServeApiError } from '@/lib/api';
import ObjectStoreCard from '@/components/dashboard/tabs/infra/ObjectStoreCard';
import StorageTab from '@/components/dashboard/tabs/StorageTab';
import { ToastProvider } from '@/lib/ToastContext';

const ENTRY = {
  hash: 'abc123def456', tenant: 'acme', run_id: 'run-1', version: 2, operation: 'tombstone',
  timestamp: '2026-01-01T00:00:00.000+00:00', size_bytes: 512,
};
const READ = { configured: true, available: true, entries: [] as unknown[] };
const UNAVAILABLE = {
  configured: false, available: false, entries: [],
  unavailable_reason: 'NOVA_OCS_BACKEND on this server does not name an object store',
  command: 'nova rebuild-metadata-db --backend <kind>',
};
const STATS = { configured: false, backend_type: 'local-wal', rebuild_source: { configured: true, backend: 's3' } };

const VIEWS = [
  ['Storage tab', () => render(<ToastProvider><StorageTab /></ToastProvider>)],
  ['Infra card', () => render(<ObjectStoreCard />)],
] as const;

beforeEach(() => {
  storageStats.mockReset().mockResolvedValue(STATS);
  storageManifestChain.mockReset().mockResolvedValue(READ);
});
afterEach(cleanup);

describe.each(VIEWS)('manifest chain on the %s', (_name, show) => {
  it('says there are no entries when an empty chain was read', async () => {
    show();
    expect(await screen.findByText('No manifest entries yet.')).toBeTruthy();
  });

  it('says why the chain is not read, with the command, and never that it is empty', async () => {
    storageManifestChain.mockResolvedValue(UNAVAILABLE);
    const { container } = show();
    expect(await screen.findByText(/does not name an object store/)).toBeTruthy();
    expect(container.textContent).toContain('nova rebuild-metadata-db --backend <kind>');
    expect(container.textContent).not.toContain('No manifest entries yet');
  });

  it.each([
    ['the store could not be listed', { ...READ, error: 'could not read manifest chain' }, 'could not read manifest chain'],
    ['the listing was cut', { ...READ, truncated: true }, 'newer entries may be missing'],
    ['every record was damaged', { ...READ, unreadable_entries: 2 }, '2 manifest entries could not be read'],
  ])('does not say there are no entries when %s', async (_case, chain, said) => {
    storageManifestChain.mockResolvedValue(chain);
    const { container } = show();
    await vi.waitFor(() => expect(container.textContent).toContain(said));
    expect(container.textContent).not.toContain('No manifest entries yet');
  });

  it('says beside the entries that the list was cut', async () => {
    storageManifestChain.mockResolvedValue({ ...READ, entries: [ENTRY], truncated: true });
    const { container } = show();
    await vi.waitFor(() => expect(container.textContent).toContain('newer entries may be missing'));
  });
});

const BUSY = 'Not read: 4 reads of the manifest chain are already running. Try again in a few seconds.';

describe.each(VIEWS)('a chain read that is refused or stops early, on the %s', (_name, show) => {
  it('shows the refusal, never an empty chain', async () => {
    storageManifestChain.mockRejectedValue(new ServeApiError(429, BUSY));
    const { container } = show();
    await vi.waitFor(() => expect(container.textContent).toContain('already running'));
    expect(container.textContent).not.toContain('No manifest entries yet');
    expect(container.textContent).not.toContain('Loading');
  });

  it('says beside the entries that the read stopped at its time', async () => {
    storageManifestChain.mockResolvedValue({ ...READ, entries: [ENTRY], timed_out: true });
    const { container } = show();
    await vi.waitFor(() => expect(container.textContent).toContain('stopped at its time limit'));
  });

  it('does not say there are no entries when it stopped before the first one', async () => {
    storageManifestChain.mockResolvedValue({ ...READ, timed_out: true });
    const { container } = show();
    await vi.waitFor(() => expect(container.textContent).toContain('stopped at its time limit'));
    expect(container.textContent).not.toContain('No manifest entries yet');
  });
});

describe('a refused chain read on the Infra card', () => {
  it('leaves the statistics on the card', async () => {
    storageStats.mockResolvedValue({ configured: true, backend_type: 'local-wal' });
    storageManifestChain.mockRejectedValue(new ServeApiError(429, BUSY));
    const { container } = render(<ObjectStoreCard />);
    expect(await screen.findByText('local-wal')).toBeTruthy();
    expect(container.textContent).toContain('already running');
    expect(container.textContent).not.toContain('Could not load');
  });

  it('keeps the entries it had when a refresh is refused', async () => {
    storageManifestChain.mockResolvedValue({ ...READ, entries: [ENTRY] });
    render(<ObjectStoreCard />);
    await screen.findByText('acme');
    storageManifestChain.mockRejectedValue(new ServeApiError(429, BUSY));
    fireEvent.click(screen.getByRole('button', { name: 'Refresh' }));
    expect(await screen.findByText(/already running/)).toBeTruthy();
    expect(screen.getByText('acme')).toBeTruthy();
  });
});

describe('manifest chain entries', () => {
  it('the Infra card shows the tenant and a tombstone', async () => {
    storageManifestChain.mockResolvedValue({ ...READ, entries: [ENTRY] });
    render(<ObjectStoreCard />);
    expect(await screen.findByText('acme')).toBeTruthy();
    expect(screen.getByText('tombstone')).toBeTruthy();
  });
});

describe('Storage tab: which store a line is about', () => {
  const show = () => render(<ToastProvider><StorageTab /></ToastProvider>);

  it('names the local folder and the configured s3 store apart', async () => {
    show();
    expect(await screen.findByText('Local folder store: not configured.')).toBeTruthy();
    expect(screen.getByText(/settings name an s3 store/)).toBeTruthy();
  });

  it('heads the local figures as the local folder', async () => {
    storageStats.mockResolvedValue({ ...STATS, configured: true });
    show();
    expect(await screen.findByText('Local folder store')).toBeTruthy();
  });

  it.each([
    [{ configured: false, backend: 'local' }, /is unset or local/],
    [{ configured: false, backend: 's3' }, /names s3, but not the settings to open it/],
    [{ configured: false, backend: null }, /names no backend that NovaFabric knows/],
  ])('says why no store is named: %o', async (rebuild_source, said) => {
    storageStats.mockResolvedValue({ ...STATS, rebuild_source });
    show();
    expect(await screen.findByTestId('object-store-source')).toHaveTextContent(said);
  });

  it('says nothing about a store that an older server does not report', async () => {
    storageStats.mockResolvedValue({ configured: false, backend_type: 'local-wal' });
    show();
    expect(await screen.findByText('Local folder store: not configured.')).toBeTruthy();
    expect(screen.queryByTestId('object-store-source')).toBeNull();
  });
});

describe.each(VIEWS)('who writes the chain, on the %s', (_name, show) => {
  it.each([
    ['is empty', READ],
    ['has entries', { ...READ, entries: [ENTRY] }],
    ['is not read here', UNAVAILABLE],
  ])('says that no nova command writes it, when it %s', async (_case, chain) => {
    storageManifestChain.mockResolvedValue(chain);
    const { container } = show();
    await vi.waitFor(() => expect(container.textContent).toContain('No nova command writes this chain'));
    expect(container.textContent).toContain('ObjectCapsuleStore.put_capsule()');
  });
});

describe('the Infra card does not promise a writer', () => {
  it('does not say that nova capture uses the object store', async () => {
    const { container } = render(<ObjectStoreCard />);
    await screen.findByText('No manifest entries yet.');
    expect(container.textContent).not.toContain('used transparently by nova capture');
  });

  it('does not offer a setting as a way to store something locally', async () => {
    const { container } = render(<ObjectStoreCard />);
    expect(await screen.findByText('Local folder store: not configured.')).toBeTruthy();
    expect(container.textContent).not.toContain('local WAL path');
    expect(container.textContent).not.toContain('to enable');
    expect(container.textContent).toContain('which NovaFabric does not write');
  });
});
