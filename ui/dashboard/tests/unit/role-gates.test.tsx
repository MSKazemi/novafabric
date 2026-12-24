/**
 * Issue #276 — a write control follows the scope the server reports for the
 * connected credential (`access` in `/api/version`): disabled, with the scope it
 * needs. Anything the server does not say leaves the control enabled, because the
 * server decides each request.
 */
import { render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const serverVersion = vi.fn();
const incidentList = vi.fn();

vi.mock('@/lib/api', async (orig) => ({
  ...(await orig<typeof import('@/lib/api')>()),
  api: {
    serverVersion: () => serverVersion(),
    incidentList: () => incidentList(),
    incidentTransition: vi.fn(),
    incidentExport: vi.fn(),
    doctor: async () => ({ ok: true, checks: [] }),
    daemonStatus: async () => ({ alive: true }),
    flushJwksCache: vi.fn(),
  },
  getConnection: () => ({ token: 'tok', base: 'http://nova.test' }),
}));

import IncidentsTab from '@/components/dashboard/tabs/IncidentsTab';
import OpsTab from '@/components/dashboard/tabs/OpsTab';
import type { ServerVersionInfo } from '@/lib/api';
import { actionAvailability } from '@/lib/capabilityState';
import {
  FEATURE_CAPABILITY, capabilityState, forgetCapabilities, resetCapabilityStore, routeRefusal,
} from '@/lib/featureGate';
import {
  CAPABILITY_LABELS, DASHBOARD_API_CONTRACT, diagnoseContract, resetServerVersionCache,
} from '@/lib/versionContract';

const TRANSITION = 'POST /api/incidents/{incident_id}/transition';
const READ_ONLY = {
  held_scope: 'read',
  refused: {
    'POST /api/incidents': 'operate',
    [TRANSITION]: 'operate',
    'POST /api/admin/flush-jwks-cache': 'admin',
  },
};

const info = (access?: unknown) => ({
  service: 'nova-serve',
  version: '0.0.0',
  build_sha: 'unknown',
  api_contract: DASHBOARD_API_CONTRACT,
  capabilities: Object.keys(CAPABILITY_LABELS),
  flag_dependent: [],
  ...(access === undefined ? {} : { access }),
});
const diagnose = (access?: unknown) =>
  diagnoseContract({ kind: 'ok', info: info(access) as unknown as ServerVersionInfo });

const button = (name: string | RegExp) => screen.findByRole('button', { name });

beforeEach(() => {
  resetServerVersionCache();
  resetCapabilityStore();
  serverVersion.mockReset();
  incidentList.mockReset().mockResolvedValue({
    ok: true, count: 1, total: 1, truncated: false,
    incidents: [{
      id: 'inc-1', title: 'Model leaked data', classification: 'privacy', severity: 'high',
      status: 'open', occurred_at: '2026-12-01T10:00:00+00:00', aware_at: null, run_ids: [], deadlines: [],
    }],
  });
  // DataTable is virtualized: give the scroller and rows a size in jsdom.
  vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockReturnValue(600);
  vi.spyOn(HTMLElement.prototype, 'clientWidth', 'get').mockReturnValue(1024);
  vi.spyOn(HTMLElement.prototype, 'offsetHeight', 'get').mockReturnValue(40);
});
afterEach(() => { vi.restoreAllMocks(); });

describe('routeRefusal and actionAvailability (pure)', () => {
  const gate = (access: unknown, stale = false) => {
    const d = diagnose(access);
    const feature = FEATURE_CAPABILITY.incidentTransition;
    return actionAvailability(feature, capabilityState(d, feature.capability), null, stale, routeRefusal(d, feature.route));
  };

  it('disables a refused write and names both scopes', () => {
    const a = gate(READ_ONLY);
    expect(a).toMatchObject({ status: 'not-permitted', enabled: false });
    expect(a.reason).toContain('"operate"');
    expect(a.reason).toContain('"read"');
  });

  it('a stale answer does not disable', () => {
    expect(gate(READ_ONLY, true)).toMatchObject({ status: 'stale', enabled: true });
  });

  it.each([
    ['absent (an older server)', undefined],
    ['null', null],
    ['without a held scope', { refused: { [TRANSITION]: 'operate' } }],
    ['with a list instead of a map', { held_scope: 'read', refused: [TRANSITION] }],
    ['with a scope that is not text', { held_scope: 'read', refused: { [TRANSITION]: 1 } }],
  ])('access %s is not a refusal', (_name, access) => {
    expect(gate(access)).toMatchObject({ status: 'supported', enabled: true });
  });

  it('a name every object inherits is not a refusal', () => {
    expect(routeRefusal(diagnose({ held_scope: 'read', refused: {} }), 'toString')).toBeNull();
  });
});

describe('Incidents tab', () => {
  it('disables the status change and "Open incident" for a read credential, with the reason', async () => {
    serverVersion.mockResolvedValue(info(READ_ONLY));
    render(<IncidentsTab />);
    const notes = await screen.findAllByTestId('action-not-permitted');
    expect(notes.map((n) => n.textContent).join(' ')).toContain('needs the "operate" scope');
    const change = await button('→ reported');
    expect(change).toBeDisabled();
    const described = document.getElementById(change.getAttribute('aria-describedby') ?? '');
    expect(described).toHaveTextContent('Changing an incident status needs the "operate" scope');
    expect(await button('Open incident')).toBeDisabled();
  });

  it.each([
    ['the credential holds the scope', { held_scope: 'operate', refused: {} }],
    ['the server is too old to say', undefined],
  ])('keeps them enabled when %s', async (_name, access) => {
    serverVersion.mockResolvedValue(info(access));
    render(<IncidentsTab />);
    const change = await button('→ reported');
    await waitFor(() => expect(serverVersion).toHaveBeenCalled());
    await new Promise((r) => setTimeout(r, 0));
    expect(change).toBeEnabled();
    expect(screen.queryByTestId('action-not-permitted')).toBeNull();
  });

  it('asks again after a disconnect: the next credential may hold another scope', async () => {
    serverVersion.mockResolvedValueOnce(info(READ_ONLY)).mockResolvedValue(info({ held_scope: 'admin', refused: {} }));
    const first = render(<IncidentsTab />);
    await screen.findAllByTestId('action-not-permitted');
    first.unmount();
    forgetCapabilities();
    render(<IncidentsTab />);
    await waitFor(() => expect(serverVersion).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(screen.getByRole('button', { name: '→ reported' })).toBeEnabled());
    expect(screen.queryByTestId('action-not-permitted')).toBeNull();
  });
});

describe('Ops tab', () => {
  it('disables the JWKS flush without admin, with the reason', async () => {
    serverVersion.mockResolvedValue(info(READ_ONLY));
    render(<OpsTab />);
    expect(await screen.findByTestId('action-not-permitted')).toHaveTextContent('needs the "admin" scope');
    expect(await button('Flush JWKS cache')).toBeDisabled();
  });

  it('keeps it enabled for an admin credential', async () => {
    serverVersion.mockResolvedValue(info({ held_scope: 'admin', refused: {} }));
    render(<OpsTab />);
    const flush = await button('Flush JWKS cache');
    await waitFor(() => expect(serverVersion).toHaveBeenCalled());
    await new Promise((r) => setTimeout(r, 0));
    expect(flush).toBeEnabled();
  });
});
