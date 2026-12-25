/**
 * #283 — a refused or failed request is shown as one, with its reason. It is never
 * shown as "nothing configured". The server answers "not configured" with a 200.
 */
import { cleanup, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import StorageTab from '@/components/dashboard/tabs/StorageTab';
import SealTab from '@/components/dashboard/tabs/SealTab';
import BackupCard from '@/components/dashboard/tabs/infra/BackupCard';
import ObjectStoreCard from '@/components/dashboard/tabs/infra/ObjectStoreCard';
import { api, ServeApiError } from '@/lib/api';

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

const quiet = () => {
  vi.spyOn(api, 'listRuns').mockResolvedValue({ runs: [] } as never);
  vi.spyOn(api, 'storageManifestChain').mockResolvedValue({ entries: [] } as never);
};

const refused = () => Promise.reject(new ServeApiError(403, 'token lacks the read scope'));
const broken = () => Promise.reject(new ServeApiError(500, 'policy store is locked'));

describe('Seal tab', () => {
  it.each([
    [refused, /refused/i, 'token lacks the read scope'],
    [broken, /could not load/i, 'policy store is locked'],
  ])('does not report a failed policy read as "no policy"', async (reply, headline, reason) => {
    quiet();
    vi.spyOn(api, 'sealGetPolicy').mockImplementation(reply as never);
    render(<SealTab />);
    const alert = await screen.findByText(reason, { exact: false });
    expect(alert.closest('[role="alert"]')!.textContent).toMatch(headline);
    expect(screen.queryByText('No promotion policy configured')).toBeNull();
  });

  it('still says "no policy" when the server says so', async () => {
    quiet();
    vi.spyOn(api, 'sealGetPolicy').mockResolvedValue({ configured: false, version: null, predicate: null, created_at: null });
    render(<SealTab />);
    expect(await screen.findByText('No promotion policy configured')).toBeTruthy();
  });
});

describe('Storage tab', () => {
  it('does not report a refused read as "not configured" or "no collector"', async () => {
    quiet();
    vi.spyOn(api, 'storageStats').mockImplementation(refused);
    vi.spyOn(api, 'collectorStatus').mockImplementation(refused);
    render(<StorageTab />);
    await waitFor(() => expect(screen.getAllByRole('alert')).toHaveLength(2));
    expect(screen.queryByText(/Local folder store: not configured/)).toBeNull();
    expect(screen.queryByText(/No collector detected/)).toBeNull();
  });

  it('says "not configured" when the server says so', async () => {
    quiet();
    vi.spyOn(api, 'storageStats').mockResolvedValue({ configured: false, backend_type: 'local-wal' } as never);
    vi.spyOn(api, 'collectorStatus').mockResolvedValue({ detected: false } as never);
    render(<StorageTab />);
    expect(await screen.findByText(/Local folder store: not configured/)).toBeTruthy();
    expect(await screen.findByText(/No collector detected/)).toBeTruthy();
    expect(screen.queryByText('Chunks')).toBeNull(); // no empty tiles beside it
  });

  it('claims nothing while the answer is still on its way', () => {
    quiet();
    vi.spyOn(api, 'storageStats').mockReturnValue(new Promise(() => {}));
    vi.spyOn(api, 'collectorStatus').mockReturnValue(new Promise(() => {}));
    render(<StorageTab />);
    expect(screen.queryByText(/Local folder store: not configured/)).toBeNull();
    expect(screen.queryByText(/No collector detected/)).toBeNull();
  });
});

describe('Infrastructure cards', () => {
  it('says the backup listing was refused instead of "checking" forever', async () => {
    vi.spyOn(api, 'backupStatus').mockImplementation(refused);
    render(<BackupCard />);
    expect((await screen.findByRole('alert')).textContent).toMatch(/refused/i);
    expect(screen.queryByText('Checking backups…')).toBeNull();
  });

  it('says the object store read failed instead of showing nothing', async () => {
    vi.spyOn(api, 'storageStats').mockImplementation(broken);
    vi.spyOn(api, 'storageManifestChain').mockResolvedValue({ entries: [] } as never);
    render(<ObjectStoreCard />);
    expect((await screen.findByRole('alert')).textContent).toContain('policy store is locked');
  });
});
