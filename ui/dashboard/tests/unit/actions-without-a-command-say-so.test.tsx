/**
 * An action with no `nova` command says so where it is confirmed or offered (#1041).
 * `action-commands.test.ts` holds the list of write requests and the reason for each gap.
 */
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

vi.mock('@/lib/api', async (orig) => ({
  ...(await orig<typeof import('@/lib/api')>()),
  // The preview never answers: the confirmation stays open while it is worked out.
  api: { previewEvidenceCart: () => new Promise(() => {}) },
}));

import EvidenceCartPanel from '@/components/dashboard/EvidenceCartPanel';
import { IssueTokenDialog, TokenRow } from '@/components/dashboard/tabs/admin/TokensPanel';
import MaintenanceCard from '@/components/dashboard/tabs/infra/MaintenanceCard';

afterEach(() => {
  cleanup();
  sessionStorage.clear();
});

describe('no CLI command', () => {
  it('maintenance: a command for the index and the graph, none for the topology', () => {
    render(<MaintenanceCard />);
    expect(screen.getByText(/No CLI command re-seeds the topology store/)).toBeTruthy();
    expect(screen.getByText('nova ingest-capsule --all')).toBeTruthy();
    expect(screen.getByText(
      "nova kg ingest --all --capsule-dir '<capsule_dir>' --path '<capsule_dir>/.nova/kg/nova_kg.kuzu'",
    )).toBeTruthy();
  });

  it('console tokens, said before issuing and before revoking', () => {
    const first = render(<IssueTokenDialog onClose={vi.fn()} onIssued={vi.fn()} />);
    fireEvent.change(screen.getByLabelText('Label'), { target: { value: 'ci' } });
    fireEvent.click(screen.getByRole('button', { name: 'Issue token' }));
    expect(screen.getByText(/No CLI command issues a console token\.$/)).toBeTruthy();
    first.unmount();
    const token = { label: 'ci', fingerprint: 'fp-1', created_at: '2026-01-01T00:00:00Z', revoked: false };
    render(<table><tbody><TokenRow token={token} onRevoked={vi.fn()} /></tbody></table>);
    fireEvent.click(screen.getByRole('button', { name: 'revoke' }));
    expect(screen.getByText(/No CLI command revokes a console token\.$/)).toBeTruthy();
  });

  it('the evidence cart, in the confirmation', () => {
    sessionStorage.setItem('nova.evidenceCart.v1', JSON.stringify([{ kind: 'run', ref: 'A', added_at: 't' }]));
    render(<EvidenceCartPanel />);
    fireEvent.click(screen.getByTestId('cart-export'));
    expect(screen.getByRole('dialog').textContent)
      .toContain('No CLI command builds this cart bundle. nova verify checks the file offline.');
  });
});
