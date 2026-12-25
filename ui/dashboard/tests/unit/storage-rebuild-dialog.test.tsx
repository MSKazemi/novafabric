/**
 * "Rebuild metadata DB" writes a new database file beside the live one. Its dialog must say
 * so, and the answer's path must be on the page. The button is there only when the server
 * says that it can open the store that holds the chain log. Where it can, but this server or
 * credential does not allow the call, the command to copy is shown too.
 */
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const TARGET = '/home/u/.novafabric/exports/nova-metadata-rebuild.db';
const rebuildMetadataDb = vi.fn();
const storageStats = vi.fn();
const serverVersion = vi.fn();

vi.mock('@/lib/api', async (orig) => ({
  ...(await orig<typeof import('@/lib/api')>()),
  api: {
    collectorStatus: async () => ({ detected: false }),
    storageStats: () => storageStats(),
    storageManifestChain: async () => ({ configured: false, entries: [] }),
    rebuildMetadataDb: () => rebuildMetadataDb(),
    serverVersion: () => serverVersion(),
  },
  getConnection: () => ({ token: 'tok', base: 'http://nova.test' }),
}));

import StorageTab from '@/components/dashboard/tabs/StorageTab';
import { ToastProvider } from '@/lib/ToastContext';
import { resetCapabilityStore } from '@/lib/featureGate';
import { CAPABILITY_LABELS, DASHBOARD_API_CONTRACT, resetServerVersionCache } from '@/lib/versionContract';

const show = () => render(<ToastProvider><StorageTab /></ToastProvider>);
const serverSays = (rebuild_source?: { configured: boolean; backend: string | null }) =>
  storageStats.mockResolvedValue({ configured: false, backend_type: 'local-wal', rebuild_source });
const rebuildButton = () => screen.queryByRole('button', { name: 'Rebuild metadata DB' });
const note = () => screen.findByRole('note', { name: 'Metadata rebuild: not available here' });
const versionSays = (over: object = {}) => serverVersion.mockResolvedValue({
  service: 'nova-serve', version: '0.0.0', build_sha: 'unknown', api_contract: DASHBOARD_API_CONTRACT,
  capabilities: Object.keys(CAPABILITY_LABELS), flag_dependent: [], ...over,
});

beforeEach(() => {
  rebuildMetadataDb.mockReset();
  storageStats.mockReset();
  serverSays({ configured: true, backend: 's3' });
  resetServerVersionCache();
  resetCapabilityStore();
  serverVersion.mockReset();
  versionSays();
});

async function openDialog() {
  show();
  fireEvent.click(await screen.findByRole('button', { name: 'Rebuild metadata DB' }));
  return screen.findByRole('dialog');
}

describe('Storage tab: rebuild metadata DB', () => {
  it('says it writes a separate file and leaves the live database', async () => {
    const dialog = await openDialog();
    expect(dialog).toHaveTextContent('exports/nova-metadata-rebuild.db');
    expect(dialog).toHaveTextContent('The live database is not replaced');
    expect(dialog).not.toHaveTextContent(/reconstruct the metadata DB/);
  });

  it.each([
    ['a full rebuild', { ok: true, target_db: TARGET, capsules_found: 2, time_to_replay_seconds: 0.1 }],
    ['a partial one', { ok: false, target_db: TARGET, capsules_found: 2, failures: 1 }],
  ])('shows the path of the file written by %s', async (_name, answer) => {
    rebuildMetadataDb.mockResolvedValue(answer);
    const dialog = await openDialog();
    fireEvent.click(within(dialog).getByRole('button', { name: 'Rebuild' }));
    expect(await screen.findByText(TARGET)).toBeInTheDocument();
  });

  it.each(['s3', 'minio', 'ceph_rgw'])('names the %s backend it will read from', async (backend) => {
    serverSays({ configured: true, backend });
    expect(await openDialog()).toHaveTextContent(`from the server's ${backend} store`);
    expect(screen.queryByRole('note', { name: /Metadata rebuild/ })).toBeNull();
  });
});

describe('Storage tab: a server that cannot rebuild', () => {
  it.each([
    ['the local backend', { configured: false, backend: 'local' }, 'this server uses the in-memory local backend', '<kind>'],
    ['a kind without its settings', { configured: false, backend: 'minio' }, 'names the minio backend, but not the settings', 'minio'],
    ['a kind the command cannot open either', { configured: false, backend: 'gcs' }, 'names the gcs backend, but not the settings', '<kind>'],
    ['an unknown kind', { configured: false, backend: null }, 'names no backend that NovaFabric knows', '<kind>'],
    ['no answer about it (older server)', undefined, 'did not say whether it can open one', '<kind>'],
  ])('with %s: no button, the reason and the command', async (_name, source, reason, kind) => {
    serverSays(source);
    show();
    const box = await note();
    expect(box).toHaveTextContent('needs the store that holds the chain log');
    expect(box).toHaveTextContent(reason);
    expect(within(box).getByText(`nova rebuild-metadata-db --backend ${kind}`, { selector: 'code' })).toBeInTheDocument();
    expect(within(box).getByRole('button', { name: /copy/i })).toBeInTheDocument();
    expect(rebuildButton()).toBeNull();
    expect(screen.queryByText(/Confirmation required/)).toBeNull();
  });

  it('claims nothing about the backend when the answer could not be read', async () => {
    storageStats.mockRejectedValue(new Error('down'));
    show();
    expect(await note()).toHaveTextContent('did not say whether it can open one');
    expect(rebuildButton()).toBeNull();
  });

  it('offers nothing while it is still asking', () => {
    storageStats.mockReturnValue(new Promise(() => {}));
    show();
    expect(screen.getByText(/Checking whether this server can rebuild/)).toBeInTheDocument();
    expect(rebuildButton()).toBeNull();
    expect(screen.queryByRole('note', { name: /Metadata rebuild/ })).toBeNull();
  });
});

describe('Storage tab: a store is configured, but the rebuild is not allowed', () => {
  const command = 'nova rebuild-metadata-db --backend s3';

  it.each([
    ['a credential without the scope', { access: { held_scope: 'read', refused: { 'POST /api/admin/rebuild-metadata-db': 'admin' } } }, 'needs the "admin" scope'],
    ['a server that does not serve it', { capabilities: [] }, 'does not serve this view'],
  ])('with %s: says why and gives the command to copy', async (_name, version, reason) => {
    versionSays(version);
    show();
    await waitFor(() => expect(rebuildButton()).toBeDisabled());
    const section = rebuildButton()!.closest('section')!;
    expect(section).toHaveTextContent(reason);
    expect(within(section).getByText(command, { selector: 'code' })).toBeInTheDocument();
  });

  it('gives no second command where the button works', async () => {
    show();
    await waitFor(() => expect(rebuildButton()).toBeEnabled());
    await waitFor(() => expect(serverVersion).toHaveBeenCalled());
    expect(screen.queryByText(command, { selector: 'code' })).toBeNull();
  });
});
