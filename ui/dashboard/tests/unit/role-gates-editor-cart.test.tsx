/**
 * Issue #276 — the dashboard editor's Save and the evidence cart export follow the
 * scope the server reports, like the controls in role-gates.test.tsx.
 */
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const serverVersion = vi.fn();
const validate = vi.fn();
const apply = vi.fn();
const preview = vi.fn();

vi.mock('@/lib/api', async (orig) => ({
  ...(await orig<typeof import('@/lib/api')>()),
  api: {
    serverVersion: () => serverVersion(),
    validateDashboardDocument: () => validate(),
    applyDashboardDocument: () => apply(),
    previewEvidenceCart: () => preview(),
    exportEvidenceCart: vi.fn(),
  },
  getConnection: () => ({ token: 'tok', base: 'http://nova.test' }),
}));

import EvidenceCartPanel from '@/components/dashboard/EvidenceCartPanel';
import DashboardEditor from '@/components/dashboard/dashboards/DashboardEditor';
import { ToastProvider } from '@/lib/ToastContext';
import { resetCapabilityStore } from '@/lib/featureGate';
import { CAPABILITY_LABELS, DASHBOARD_API_CONTRACT, resetServerVersionCache } from '@/lib/versionContract';

const READ_ONLY = {
  held_scope: 'read',
  refused: { 'POST /api/dashboards/apply': 'operate', 'POST /api/evidence/cart/export': 'admin' },
};
const answers = (access?: unknown) => serverVersion.mockResolvedValue({
  service: 'nova-serve', version: '0.0.0', build_sha: 'unknown',
  api_contract: DASHBOARD_API_CONTRACT, capabilities: Object.keys(CAPABILITY_LABELS), flag_dependent: [],
  ...(access === undefined ? {} : { access }),
});
const versionRead = async () => {
  await waitFor(() => expect(serverVersion).toHaveBeenCalled());
  await new Promise((r) => setTimeout(r, 0));
};

beforeEach(() => {
  resetServerVersionCache();
  resetCapabilityStore();
  sessionStorage.clear();
  [serverVersion, validate, apply, preview].forEach((f) => f.mockReset());
});

describe('dashboard editor', () => {
  const validated = async () => {
    validate.mockResolvedValue({
      ok: true, kind: 'widget', id: 'w1', title: 'New', action: 'create', normalized: '{}\n', existing: null,
      proposed_sha256: 'p', current_sha256: null, warnings: [], cli_equivalent: 'nova dashboard show w1',
    });
    render(<ToastProvider><DashboardEditor initialText="{}" onSaved={() => {}} onClose={() => {}} /></ToastProvider>);
    await versionRead();
    fireEvent.click(screen.getByRole('button', { name: 'Validate' }));
    await screen.findByTestId('accepted');
    return screen.getByRole('button', { name: 'Save' });
  };

  it('keeps Save disabled without the scope and says why; Validate still works', async () => {
    answers(READ_ONLY);
    const save = await validated();
    expect(save).toBeDisabled();
    expect(document.getElementById(save.getAttribute('aria-describedby') ?? '')).toHaveTextContent('needs the "operate" scope');
    expect(screen.queryByText(/then Save\./)).toBeNull();
    fireEvent.click(save);
    expect(apply).not.toHaveBeenCalled();
  });

  it.each([
    ['the credential holds the scope', { held_scope: 'operate', refused: {} }],
    ['the server is too old to say', undefined],
  ])('offers Save when %s', async (_name, access) => {
    answers(access);
    expect(await validated()).toBeEnabled();
    expect(screen.queryByTestId('action-not-permitted')).toBeNull();
  });
});

describe('evidence cart', () => {
  const cart = async () => {
    sessionStorage.setItem('nova.evidenceCart.v1', JSON.stringify([
      { kind: 'run', ref: 'A', added_at: '2026-12-02T00:00:00Z', added_from: '/dashboard?tab=runs' },
    ]));
    render(<EvidenceCartPanel />);
    await versionRead();
    return screen.getByTestId('cart-export');
  };

  it('disables the export without admin, says why, and asks for no preview', async () => {
    answers(READ_ONLY);
    const button = await cart();
    expect(await screen.findByTestId('action-not-permitted')).toHaveTextContent('needs the "admin" scope');
    expect(button).toBeDisabled();
    expect(button.title).toMatch(/^Not permitted: /);
    expect(document.getElementById(button.getAttribute('aria-describedby') ?? '')).toHaveTextContent('"admin"');
    fireEvent.click(button);
    expect(preview).not.toHaveBeenCalled();
  });

  it.each([
    ['the credential is admin', { held_scope: 'admin', refused: {} }],
    ['the server is too old to say', undefined],
  ])('offers the export when %s', async (_name, access) => {
    answers(access);
    expect(await cart()).toBeEnabled();
    expect(screen.queryByTestId('action-not-permitted')).toBeNull();
  });
});
