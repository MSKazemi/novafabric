/**
 * The Integrity panel's headline (issue #261): "Seal verified" requires the
 * server's `valid: true` AND no component check that reported `false` AND no
 * failed check in the per-check Trust Center list. A component that is null
 * or absent reads "not checked", never as a pass.
 */
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it } from 'vitest';
import { IntegrityPanel, integrityHeadline } from '@/components/dashboard/tabs/runs/ExplorerPanels';
import type { CapsuleVerifyResult } from '@/lib/api';

async function headlineFor(result: CapsuleVerifyResult): Promise<HTMLElement> {
  const user = userEvent.setup();
  render(<IntegrityPanel runId="R1" verify={async () => result} />);
  await user.click(screen.getByRole('button', { name: 'Verify seal' }));
  return screen.findByTestId('integrity-verdict');
}

const ALL_TRUE: CapsuleVerifyResult = {
  sealed: true, configured: true, signature_ok: true, timestamp_ok: true,
  log_integrity_ok: true, valid: true,
};

describe('IntegrityPanel headline', () => {
  it('reads "Seal verified" when the verdict is valid and every component check passed', async () => {
    const h = await headlineFor(ALL_TRUE);
    expect(h).toHaveTextContent('Seal verified');
    expect(h).not.toHaveTextContent('FAILED');
  });

  it('does not read "Seal verified" when valid is true but the signature failed', async () => {
    const h = await headlineFor({ ...ALL_TRUE, signature_ok: false });
    expect(h).not.toHaveTextContent('Seal verified');
    expect(h).toHaveTextContent('Seal verification FAILED');
    expect(h).toHaveAttribute('data-headline', 'failed');
    expect(screen.getAllByText('DSSE signature')[0].parentElement).toHaveTextContent('failed');
    expect(screen.getByTestId('trust-verdict')).toHaveTextContent('Verification failed');
  });

  it.each([
    ['timestamp_ok', 'RFC 3161 timestamp'],
    ['log_integrity_ok', 'Merkle log inclusion'],
  ] as const)('does not read "Seal verified" when valid is true but %s is false', async (field, label) => {
    const h = await headlineFor({ ...ALL_TRUE, [field]: false });
    expect(h).not.toHaveTextContent('Seal verified');
    expect(h).toHaveTextContent('FAILED');
    expect(screen.getAllByText(label)[0].parentElement).toHaveTextContent('failed');
  });

  it('shows a null component as "not checked", never as ok', async () => {
    await headlineFor({ ...ALL_TRUE, timestamp_ok: null });
    const row = screen.getAllByText('RFC 3161 timestamp')[0].parentElement!;
    expect(row).toHaveTextContent('not checked');
    expect(row).not.toHaveTextContent(/\bok\b/);
  });

  it('says "No verdict" rather than pass or fail when the server sent none', async () => {
    const { valid: _omit, ...noVerdict } = ALL_TRUE;
    const h = await headlineFor(noVerdict);
    expect(h).toHaveTextContent('No verdict');
    expect(h).not.toHaveTextContent('Seal verified');
  });
});

describe('integrityHeadline (pure)', () => {
  const checks = (sig: boolean | null | undefined) => [
    { label: 'DSSE signature', ok: sig },
    { label: 'RFC 3161 timestamp', ok: true },
    { label: 'Merkle log inclusion', ok: true },
  ];

  it('a failed component outranks valid: true', () => {
    expect(integrityHeadline({ ...ALL_TRUE, signature_ok: false }, checks(false)).kind).toBe('failed');
  });

  it('valid: false is failed even when every component is true', () => {
    expect(integrityHeadline({ ...ALL_TRUE, valid: false }, checks(true)).kind).toBe('failed');
  });

  it('only valid: true with no failed check is a pass', () => {
    expect(['verified', 'partial']).toContain(integrityHeadline(ALL_TRUE, checks(true)).kind);
  });
});
