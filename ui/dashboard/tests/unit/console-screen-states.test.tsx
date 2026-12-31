/**
 * The screens of the eval, provenance and consent commands: reached from the command palette,
 * and every state drawn by the shared components.
 */
import { cleanup, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { CapabilityState } from '@/lib/featureGate';

const served = vi.hoisted(() => ({ state: { state: 'available' } as unknown }));
const consoleRead = vi.hoisted(() => vi.fn());
const getRunManifest = vi.hoisted(() => vi.fn());

vi.mock('@/lib/featureGate', async (orig) => ({
  ...(await orig<typeof import('@/lib/featureGate')>()),
  useCapabilityState: () => served.state as CapabilityState,
}));
vi.mock('@/lib/api', async (orig) => {
  const real = await orig<typeof import('@/lib/api')>();
  return { ...real, api: { ...real.api, consoleRead, getRunManifest } };
});

import { navPaletteCommands } from '@/components/dashboard/paletteCommands';
import ConsentCheck from '@/components/evidence/ConsentCheck';
import ProvenanceVerify from '@/components/evidence/ProvenanceVerify';
import RunRecordsPanel from '@/components/evidence/RunRecordsPanel';
import { ServeApiError } from '@/lib/api';
import { NAV_GROUPS } from '@/lib/tabRegistry';

const answer = (result: unknown, over: Record<string, unknown> = {}) => ({
  operation: 'x', result, truncated: false, warnings: [], ...over,
});
const verdict = (over: Record<string, unknown> = {}) => ({
  bound_content_hash: `sha256:${'a'.repeat(64)}`, direction: 'input', bound_against: 'blob_bytes',
  not_rechecked: null, active_manifest_ok: true, hard_binding_ok: true, cert_chain_ok: null,
  cert_chain_reason: 'no_offline_cert_chain_verifier', ...over,
});
const verified = (rows: unknown[], unestablished = 0) => answer({
  entries: rows.length, unestablished, verified: rows, honesty: 'NovaFabric verifies manifests and records claims.',
});

const press = (name: RegExp) => userEvent.click(screen.getByRole('button', { name }));

beforeEach(() => {
  served.state = { state: 'available' };
  consoleRead.mockReset();
  getRunManifest.mockReset();
  window.history.replaceState({}, '', '/dashboard/?tab=evidence');
  Element.prototype.scrollIntoView = vi.fn();
});
afterEach(cleanup);

describe('the palette opens the screens of the families', () => {
  it.each([
    ['evidence:media', 'nova provenance verify --capsule CAPSULE_DIR', 'media'],
    ['evidence:consent', 'nova consent verify --capsule CAPSULE_DIR', 'conversation'],
  ])('%s opens Evidence on its kind, with the run field focused', async (id, cli, kind) => {
    const open = vi.fn();
    const entry = navPaletteCommands(NAV_GROUPS, open).find((c) => c.id === id)!;
    expect(entry.cli).toBe(cli);
    render(<RunRecordsPanel />);
    entry.run();
    expect(open).toHaveBeenCalledWith('evidence');
    expect(new URLSearchParams(window.location.search).get('records')).toBe(kind);
    await waitFor(() => expect(document.activeElement).toBe(screen.getByLabelText('ID of the run')));
  });

  it('focuses the run field when the panel is drawn after the choice', async () => {
    navPaletteCommands(NAV_GROUPS, vi.fn()).find((c) => c.id === 'evidence:media')!.run();
    render(<RunRecordsPanel />);
    await waitFor(() => expect(document.activeElement).toBe(screen.getByLabelText('ID of the run')));
  });

  it('takes no focus when the page is only drawn', () => {
    render(<RunRecordsPanel />);
    expect(document.activeElement).toBe(document.body);
  });
});

describe('the media provenance check', () => {
  const show = () => render(<ProvenanceVerify runId="R1" />);

  it('asks for nothing until the button is pressed, then for one read of this run', async () => {
    consoleRead.mockResolvedValue(verified([verdict()]));
    show();
    expect(consoleRead).not.toHaveBeenCalled();
    await press(/^Verify bindings$/);
    expect(consoleRead.mock.calls[0].slice(0, 2)).toEqual(['provenance-verify', { run_id: 'R1' }]);
    await waitFor(() => expect(screen.getByRole('status').textContent).toContain('The binding matched now'));
    expect(screen.getByRole('button', { name: 'Verify again' })).toBeTruthy();
    expect(screen.getByText(/verifies manifests and records claims/)).toBeTruthy();
  });

  it('keeps failed, not claimed and not compared apart', async () => {
    consoleRead.mockResolvedValue(verified([
      verdict({ hard_binding_ok: false }),
      verdict({ hard_binding_ok: null }),
      verdict({ active_manifest_ok: false, hard_binding_ok: null, not_rechecked: 'manifest not found' }),
      verdict(),
    ], 3));
    show();
    await press(/^Verify bindings$/);
    await waitFor(() => expect(screen.getByRole('status').textContent).toContain('1 of 4 bindings failed'));
    const list = screen.getByRole('table', { name: 'Bindings compared now' });
    expect(list.textContent).toContain('Hash binding did not match');
    expect(list.textContent).toContain('No hash binding declared');
    expect(list.textContent).toContain('Not compared: manifest not found');
    expect(list.textContent).toContain('Certificate chain not checked');
  });

  it('never calls an unclaimed binding a match', async () => {
    consoleRead.mockResolvedValue(verified([verdict(), verdict({ hard_binding_ok: null })], 1));
    show();
    await press(/^Verify bindings$/);
    await waitFor(() => expect(screen.getByRole('status').textContent)
      .toContain('1 of 2 bindings matched now; 1 not established'));
  });

  it('says a run without the record has nothing to compare', async () => {
    consoleRead.mockResolvedValue(answer({ media_provenance: null, verified: [] }));
    show();
    await press(/^Verify bindings$/);
    await waitFor(() => expect(screen.getByText('This run recorded no media provenance to compare.')).toBeTruthy());
  });

  it('says nothing about an answer it cannot read', async () => {
    consoleRead.mockResolvedValue(answer({ verified: 'all fine' }));
    show();
    await press(/^Verify bindings$/);
    await waitFor(() => expect(screen.getByRole('alert').textContent).toContain('cannot be read'));
    expect(screen.queryByText(/matched/)).toBeNull();
  });

  it('says the list was cut and claims no count of it', async () => {
    consoleRead.mockResolvedValue({ ...verified([verdict()]), truncated: true });
    show();
    await press(/^Verify bindings$/);
    await waitFor(() => expect(screen.getByTestId('provenance-verify-part')).toBeTruthy());
    expect(screen.getByRole('status').textContent).not.toContain('All');
  });

  it.each([
    [403, 'Refused: the media provenance check'],
    [500, 'Could not load the media provenance check'],
  ])('shows a %i with the shared failed-read state', async (status, headline) => {
    consoleRead.mockRejectedValue(new ServeApiError(status, 'no'));
    show();
    await press(/^Verify bindings$/);
    await waitFor(() => expect(screen.getByRole('alert').textContent).toContain(headline));
    expect(screen.getByRole('button', { name: /Retry/ })).toBeTruthy();
    expect(screen.queryByText(/matched/)).toBeNull();
  });

  it('shows the shared not-available state on a server without the check', () => {
    served.state = { state: 'not-enabled', flag: null };
    show();
    expect(screen.queryByRole('button', { name: /Verify/ })).toBeNull();
    expect(screen.getByTestId('feature-unavailable').textContent).toContain('--console-read');
  });
});

describe('the consent check uses the shared states', () => {
  const show = () => render(<ConsentCheck runId="R1" />);

  it('not available on this server', () => {
    served.state = { state: 'not-enabled', flag: null };
    show();
    expect(screen.getByTestId('feature-unavailable').textContent).toContain('nova consent verify');
  });

  it('refused', async () => {
    consoleRead.mockRejectedValue(new ServeApiError(403, 'needs scope read'));
    show();
    await press(/Verify receipts/);
    await waitFor(() => expect(screen.getByRole('alert').textContent).toContain('Refused: the consent check'));
  });

  it('partial', async () => {
    consoleRead.mockResolvedValue({
      ...answer({ status: 'ok', verdicts: [], defects: [], binding: '' }), truncated: true,
    });
    show();
    await press(/Verify receipts/);
    await waitFor(() => expect(screen.getByTestId('consent-check-part')).toBeTruthy());
  });
});
