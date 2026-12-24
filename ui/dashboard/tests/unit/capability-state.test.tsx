/**
 * #283 (third slice) — per-action capability states and a contract-skew matrix.
 *
 * Acceptance criteria pinned here:
 * - One pure module (lib/capabilityState.ts) maps the shared `/api/version`
 *   read to supported / unsupported / not-configured / denied / unknown, and
 *   `stale` when a later re-read could not confirm it (capability-states-cli-parity).
 * - Old backend (no /api/version, or no capability list), unknown names and a
 *   failed read are `unknown`: the action stays enabled, exactly as before.
 * - An action whose capability the server leaves out is disabled, with the
 *   reason in words and the exact CLI equivalent; no call reaches the absent route.
 * - A 401/403 from the action reads as a refusal ("denied"), never as missing,
 *   and never disables the control: the server decides each request.
 */
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const serverVersion = vi.fn();
const exportEvidenceCart = vi.fn();
const listSavedViews = vi.fn();
const handlers: Record<string, unknown> = {
  serverVersion: (...a: unknown[]) => serverVersion(...a),
  exportEvidenceCart: (...a: unknown[]) => exportEvidenceCart(...a),
  // A server without the preview route: the confirmation goes on without one.
  previewEvidenceCart: async () => ({ ok: false, status: 404, message: '', unresolved: [] }),
  listSavedViews: (...a: unknown[]) => listSavedViews(...a),
  saveView: async () => ({ ok: true }),
  deleteView: async () => ({ ok: true }),
};

vi.mock('@/lib/api', () => ({
  // Any call the test does not stub rejects, the way an unmounted route would.
  api: new Proxy(
    {},
    {
      get: (_t, k: string) =>
        handlers[k] ?? (async () => { throw new Error(`not stubbed: ${k}`); }),
    },
  ),
  getConnection: () => ({ token: 'tok', base: 'http://127.0.0.1:4321' }),
  ServeApiError: class ServeApiError extends Error {},
}));

import {
  CAPABILITY_LABELS,
  DASHBOARD_API_CONTRACT,
  diagnoseContract,
  loadServerVersion,
  resetServerVersionCache,
  type VersionProbe,
} from '@/lib/versionContract';
import {
  FEATURE_CAPABILITY,
  capabilityState,
  resetCapabilityStore,
  type GatedFeature,
} from '@/lib/featureGate';
import {
  CAPABILITY_STATUSES,
  actionAvailability,
  capabilityStatus,
  refusalStatus,
} from '@/lib/capabilityState';
import EvidenceCartPanel from '@/components/dashboard/EvidenceCartPanel';
import RunsSavedViewsBar from '@/components/dashboard/tabs/runs/RunsSavedViewsBar';
import { CapsuleSummary } from '@/components/dashboard/tabs/runs/ExplorerPanels';
import type { FullCapsule, RunSummary } from '@/lib/api';

const FLAGGED = ['topology', 'topology_live'];
const ALWAYS = Object.keys(CAPABILITY_LABELS).filter((c) => !FLAGGED.includes(c));
const without = (...caps: string[]) => ALWAYS.filter((c) => !caps.includes(c));

function info(over: Record<string, unknown> = {}) {
  return {
    service: 'nova-serve',
    version: '0.110.0',
    build_sha: 'unknown',
    api_contract: DASHBOARD_API_CONTRACT,
    capabilities: [...ALWAYS],
    flag_dependent: FLAGGED,
    ...over,
  };
}
const ok = (over: Record<string, unknown> = {}): VersionProbe => ({ kind: 'ok', info: info(over) }) as VersionProbe;

/** The action state for `feature` against one probe, through the real diagnosis + gate. */
function stateFor(feature: GatedFeature, probe: VersionProbe, refusal: unknown = null) {
  return actionAvailability(feature, capabilityState(diagnoseContract(probe), feature.capability), refusal);
}

const cart = FEATURE_CAPABILITY.evidenceCartExport;
const topologyAction: GatedFeature = { capability: 'topology', feature: 'Live topology' };

beforeEach(() => {
  resetServerVersionCache();
  resetCapabilityStore();
  serverVersion.mockReset();
  exportEvidenceCart.mockReset();
  listSavedViews.mockReset();
  sessionStorage.clear();
  localStorage.clear();
});

describe('the state vocabulary', () => {
  it('is exactly supported / unsupported / not-configured / not-permitted / denied / unknown / stale', () => {
    expect([...CAPABILITY_STATUSES]).toEqual(['supported', 'unsupported', 'not-configured', 'not-permitted', 'denied', 'unknown', 'stale']);
  });

  it('maps every route-capability state, and a refusal wins', () => {
    expect(capabilityStatus({ state: 'available' })).toBe('supported');
    expect(capabilityStatus({ state: 'not-served', serverVersion: null, dashboardVersion: 'unknown' })).toBe('unsupported');
    expect(capabilityStatus({ state: 'not-enabled', flag: '--topology' })).toBe('not-configured');
    expect(capabilityStatus({ state: 'pending' })).toBe('unknown');
    expect(capabilityStatus({ state: 'unknown' })).toBe('unknown');
    expect(capabilityStatus({ state: 'available' }, 403)).toBe('denied');
  });

  it('reads a refusal by shape: only 401 and 403 are refusals', () => {
    expect(refusalStatus({ status: 403 })).toBe(403);
    expect(refusalStatus({ status: 401 })).toBe(401);
    expect(refusalStatus(403)).toBe(403);
    expect(refusalStatus({ status: 404 })).toBeNull();
    expect(refusalStatus({ status: 500 })).toBeNull();
    expect(refusalStatus(0)).toBeNull();
    expect(refusalStatus(new Error('network'))).toBeNull();
    expect(refusalStatus(null)).toBeNull();
    expect(refusalStatus(undefined)).toBeNull();
  });
});

describe('contract-skew matrix (one action: evidence cart export)', () => {
  it('new backend, capability served: supported and enabled, nothing to explain', () => {
    expect(stateFor(cart, ok())).toEqual({
      status: 'supported', enabled: true, reason: null, cli: 'nova export-evidence CAPSULE_DIR --output BUNDLE_ZIP --key KEY_PEM', unavailable: null,
    });
  });

  it('new backend without the capability: unsupported, disabled, reason + CLI equivalent', () => {
    const a = stateFor(cart, ok({ capabilities: without('evidence_cart') }));
    expect(a.status).toBe('unsupported');
    expect(a.enabled).toBe(false);
    expect(a.reason).toContain('"evidence_cart" is missing');
    expect(a.cli).toBe('nova export-evidence CAPSULE_DIR --output BUNDLE_ZIP --key KEY_PEM');
    expect(a.unavailable?.feature).toBe('Exporting the evidence cart');
  });

  it('a flag-dependent capability left off: not-configured, disabled, names the flag', () => {
    const a = stateFor(topologyAction, ok());
    expect(a.status).toBe('not-configured');
    expect(a.enabled).toBe(false);
    expect(a.reason).toContain('--topology');
    expect(a.unavailable?.enable).toBe('nova serve --experimental --topology');
  });

  it('old backend without /api/version (404): unknown, enabled as before', () => {
    expect(stateFor(cart, { kind: 'absent' })).toMatchObject({ status: 'unknown', enabled: true, reason: null });
  });

  it('old backend whose /api/version has no capabilities field: unknown, enabled', () => {
    const probe = { kind: 'ok', info: { service: 'nova-serve', version: '0.100.0', build_sha: 'unknown', api_contract: '1.0' } } as unknown as VersionProbe;
    expect(stateFor(cart, probe)).toMatchObject({ status: 'unknown', enabled: true });
  });

  it('older API contract that predates the name: unknown, not unsupported', () => {
    const a = stateFor(cart, ok({ api_contract: '0.9', capabilities: without('evidence_cart') }));
    expect(a).toMatchObject({ status: 'unknown', enabled: true });
  });

  it('newer backend (higher MINOR, extra capabilities): served actions stay supported', () => {
    const a = stateFor(cart, ok({ api_contract: '1.10', capabilities: [...ALWAYS, 'something_new'] }));
    expect(a).toMatchObject({ status: 'supported', enabled: true });
  });

  it('an unknown capability name (no recorded contract) is unknown, never unsupported', () => {
    const a = stateFor({ capability: 'not_a_capability' }, ok());
    expect(a).toMatchObject({ status: 'unknown', enabled: true, cli: null });
  });

  it('a failed /api/version read (network, refusal, malformed): unknown, enabled', () => {
    expect(stateFor(cart, { kind: 'failed' })).toMatchObject({ status: 'unknown', enabled: true });
  });

  it('denied 403 from the action: a refusal in words with the CLI equivalent, still enabled', () => {
    const a = stateFor(cart, ok(), { status: 403 });
    expect(a.status).toBe('denied');
    expect(a.enabled).toBe(true);
    expect(a.reason).toContain('HTTP 403');
    expect(a.reason).not.toMatch(/not found|missing/i);
    expect(a.cli).toBe(cart.cli);
    expect(a.unavailable).toBeNull();
  });

  it('denied 401 says the credential was rejected', () => {
    expect(stateFor(cart, ok(), 401).reason).toContain('HTTP 401');
  });

  it('a non-refusal failure (500) is not denied', () => {
    expect(stateFor(cart, ok(), { status: 500 }).status).toBe('supported');
  });
});

describe('gated actions in the console', () => {
  const run: RunSummary = {
    run_id: 'R1', status: 'error', created_at: '2026-09-20T10:00:00Z', finished_at: null,
    duration_ms: 2500, exit_code: 1, model_call_count: 0, tool_call_count: 0, mutating_tool_count: 0,
    command: ['python', 'agent.py'], novafabric_version: '0.102.1', capsule_path: '/c/R1',
  };
  const capsule = {
    run_id: 'R1', capsule_path: '/c/R1', manifest: { run_id: 'R1' }, trace: [],
    model_calls: [], tool_calls: [], lineage: [], assets: [], inputs: [], outputs: [],
  } as unknown as FullCapsule;

  function seedCart(...ids: string[]) {
    sessionStorage.setItem('nova.evidenceCart.v1', JSON.stringify(
      ids.map(ref => ({ kind: 'run', ref, added_at: '2026-10-02T00:00:00Z', added_from: '/dashboard?tab=runs' })),
    ));
  }

  it('Export evidence in the run summary is disabled with the reason and CLI when evidence is not served', async () => {
    serverVersion.mockResolvedValue(info({ capabilities: without('evidence') }));
    const onAction = vi.fn();
    render(<CapsuleSummary run={run} capsule={capsule} onAction={onAction} />);
    const button = screen.getByRole('button', { name: 'Export evidence' });
    await waitFor(() => expect(button).toBeDisabled());
    const note = screen.getByRole('note', { name: 'Exporting an Evidence Bundle: not available here' });
    expect(note).toHaveTextContent('"evidence" is missing');
    expect(note).toHaveTextContent('nova export-evidence CAPSULE_DIR --output BUNDLE_ZIP --key KEY_PEM');
    expect(button).toHaveAttribute('aria-describedby', 'run-export-unavailable');
    fireEvent.click(button);
    expect(onAction).not.toHaveBeenCalled();
  });

  it('Export evidence stays enabled, with no note, when the server serves evidence', async () => {
    serverVersion.mockResolvedValue(info());
    render(<CapsuleSummary run={run} capsule={capsule} onAction={vi.fn()} />);
    await waitFor(() => expect(serverVersion).toHaveBeenCalled());
    expect(screen.getByRole('button', { name: 'Export evidence' })).toBeEnabled();
    expect(screen.queryByTestId('feature-unavailable')).toBeNull();
  });

  it('Export cart is disabled and never calls the absent route when evidence_cart is not served', async () => {
    seedCart('A');
    serverVersion.mockResolvedValue(info({ capabilities: without('evidence_cart') }));
    render(<EvidenceCartPanel />);
    const button = screen.getByTestId('cart-export');
    await waitFor(() => expect(button).toBeDisabled());
    expect(screen.getByRole('note', { name: 'Exporting the evidence cart: not available here' }))
      .toHaveTextContent('nova export-evidence CAPSULE_DIR --output BUNDLE_ZIP --key KEY_PEM');
    fireEvent.click(button);
    expect(screen.queryByRole('dialog', { name: 'Confirm cart export' })).toBeNull();
    expect(exportEvidenceCart).not.toHaveBeenCalled();
  });

  it('a 403 from the cart export reads as a refusal with the CLI equivalent; the button stays enabled', async () => {
    seedCart('A');
    serverVersion.mockResolvedValue(info());
    exportEvidenceCart.mockResolvedValue({
      ok: false, status: 403, error: null, message: "scope 'admin' required", remedy: null, unresolved: [],
    });
    render(<EvidenceCartPanel />);
    fireEvent.click(screen.getByTestId('cart-export'));
    const confirm = screen.getByRole('button', { name: 'Export' });
    await waitFor(() => expect(confirm).toBeEnabled());
    fireEvent.click(confirm);
    const denied = await screen.findByTestId('action-denied');
    expect(denied).toHaveTextContent('Refused by the server');
    expect(denied).toHaveTextContent('HTTP 403');
    expect(denied).toHaveTextContent('nova export-evidence CAPSULE_DIR --output BUNDLE_ZIP --key KEY_PEM');
    expect(screen.queryByTestId('cart-export-done')).toBeNull();
    expect(screen.getByTestId('cart-export')).toBeEnabled();
  });

  it('server saved views are not offered, and /api/views is not called, when saved_views is not served', async () => {
    serverVersion.mockResolvedValue(info({ capabilities: without('saved_views') }));
    listSavedViews.mockResolvedValue({ views: [] });
    // The usual order: the read made on connect has answered before the Runs tab mounts.
    await loadServerVersion();
    render(
      <RunsSavedViewsBar
        current={{ search: '', statusFilter: 'all', sort: 'newest', since: '', until: '' }}
        onApply={vi.fn()}
      />,
    );
    const fallback = await screen.findByTestId('views-local-fallback');
    expect(fallback).toHaveTextContent('"saved_views" is missing');
    expect(fallback).toHaveTextContent('CLI equivalent: nova view save NAME');
    expect(listSavedViews).not.toHaveBeenCalled();
    expect(screen.queryByTestId('server-view')).toBeNull();
  });

  it('server saved views are read as before when saved_views is served', async () => {
    serverVersion.mockResolvedValue(info());
    listSavedViews.mockResolvedValue({ views: [] });
    await loadServerVersion();
    render(
      <RunsSavedViewsBar
        current={{ search: '', statusFilter: 'all', sort: 'newest', since: '', until: '' }}
        onApply={vi.fn()}
      />,
    );
    await waitFor(() => expect(listSavedViews).toHaveBeenCalledTimes(1));
    expect(screen.queryByTestId('views-local-fallback')).toBeNull();
  });
});
