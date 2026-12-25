/**
 * A control that can never do its job is not offered. `POST /api/db/upgrade`
 * always answers 501, and `nova serve` validates no OIDC token, so it holds no
 * JWKS for a flush to drop. Each place says why and gives the command.
 */
import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

vi.mock('@/lib/api', () => ({
  api: {
    doctor: async () => ({ ok: true, checks: [] }),
    daemonStatus: async () => ({ alive: true }),
    collectorStatus: async () => ({ detected: false }),
    storageStats: async () => ({ configured: false }),
    storageManifestChain: async () => ({ configured: false, entries: [] }),
  },
  getConnection: () => ({ token: 'tok', base: 'http://nova.test' }),
  ServeApiError: class ServeApiError extends Error {},
}));

import DatabaseOpsPanel from '@/components/dashboard/tabs/admin/DatabaseOpsPanel';
import FlushJwksCachePanel from '@/components/dashboard/tabs/admin/FlushJwksCachePanel';
import OpsTab from '@/components/dashboard/tabs/OpsTab';
import StorageTab from '@/components/dashboard/tabs/StorageTab';

const button = (name: RegExp) => screen.queryByRole('button', { name });
const page = () => document.body.textContent ?? '';

describe.each([
  ['Storage tab', () => <StorageTab />],
  ['Admin tab database panel', () => <DatabaseOpsPanel />],
])('%s', (_name, element) => {
  it('gives the upgrade command and the reason instead of a button', () => {
    render(element());
    expect(button(/^(db upgrade → head|run upgrade)$/i)).toBeNull();
    expect(screen.queryByLabelText('Alembic target revision')).toBeNull();
    expect(screen.getByText('nova db upgrade', { selector: 'code' })).toBeInTheDocument();
    expect(page()).toContain('The dashboard API does not run schema migrations');
    expect(page()).toContain('on the server host');
  });
});

describe.each([
  ['Ops tab', () => <OpsTab />],
  ['Admin tab JWKS panel', () => <FlushJwksCachePanel />],
])('%s', (_name, element) => {
  it('gives the flush command and says that nova serve holds no keys', () => {
    render(element());
    expect(button(/^flush( jwks)? cache$/i)).toBeNull();
    expect(
      screen.getByText('nova server flush-jwks-cache --server <url>', { selector: 'code' }),
    ).toBeInTheDocument();
    expect(page()).toContain('nova serve checks no OIDC tokens, so it holds no signing keys to flush');
  });
});
