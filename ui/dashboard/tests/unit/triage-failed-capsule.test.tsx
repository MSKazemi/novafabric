/**
 * Issue #276 — a seal alert links the capsule that failed itself, by the run view the server
 * says opens that directory, apart from the unverified run its manifest names. A server that
 * cannot or does not say is reported in words: no link, and no run id taken from the path.
 */
import { render, screen, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import EvidenceLinks from '@/components/dashboard/triage/EvidenceLinks';
import TriagePanel from '@/components/dashboard/triage/TriagePanel';
import { alertEvidenceRefs } from '@/components/dashboard/triage/evidenceRefs';
import { alertTriage } from '@/components/dashboard/triage/triageModel';
import type { AlertFailedRun, AlertRow } from '@/lib/api';

const alert = (over: Partial<AlertRow> = {}): AlertRow => ({
  id: 'AUD-1',
  timestamp: '2026-11-20T10:00:00+00:00',
  event_type: 'ops.seal.verify_failed',
  severity: 'critical',
  subject: 'capsule:3f2a',
  outcome: 'delivered',
  endpoint_id: 'webhook-1',
  attempts: 1,
  capsule_dir: '/data/capsules/run-failed',
  claimed_run_id: 'run-claimed',
  failed_run: { state: 'held', run_id: 'run-failed' },
  ...over,
});

const show = (row: AlertRow) =>
  render(
    <EvidenceLinks
      refs={alertEvidenceRefs(row, row.claimed_run_id ?? null)}
      capabilities={{ runs: { state: 'available' } }}
    />,
  );

describe('the capsule that failed', () => {
  it('links its run and Integrity views, not marked unverified, and claims no cause', () => {
    show(alert());
    const run = screen.getByTestId('evidence-ref-failed-run');
    const link = within(run).getByRole('link', { name: 'Open the failed capsule: Capsule that failed run-failed' });
    expect(new URLSearchParams(link.getAttribute('href')!.split('?')[1]).get('run')).toBe('run-failed');
    expect(within(run).queryByText('not verified')).toBeNull();
    expect(run).toHaveTextContent('as it is now; it may have changed since the alert');
    expect(run).toHaveTextContent('records that the seal check failed, not why');

    const evidence = within(screen.getByTestId('evidence-ref-failed-evidence')).getByRole('link');
    expect(evidence.getAttribute('href')).toMatch(/run=run-failed/);
    expect(evidence.getAttribute('href')).toMatch(/view=integrity/);
    // Neither the host path nor a credential goes into a URL.
    for (const a of screen.getAllByRole('link')) {
      expect(a.getAttribute('href')).not.toMatch(/token|capsules|%2F/i);
    }
  });

  it('warns when the manifest names a different run, and keeps that run unverified', () => {
    show(alert());
    expect(screen.getByTestId('evidence-ref-failed-run')).toHaveTextContent('named a different run, run-claimed');
    expect(within(screen.getByTestId('evidence-ref-run')).getByText('not verified')).toBeInTheDocument();
  });

  it('does not warn when both are the same run', () => {
    show(alert({ claimed_run_id: 'run-failed' }));
    expect(screen.getByTestId('evidence-ref-failed-run')).not.toHaveTextContent('different run');
  });

  it.each<[string, AlertFailedRun | undefined, RegExp]>([
    ['an older server', undefined, /This server does not report which of its runs/],
    ['a moved capsule', { state: 'missing', run_id: null }, /No capsule is at .* now/],
    ['another store', { state: 'outside_store', run_id: null }, /not directly inside this server's capsule store/],
    ['a linked directory', { state: 'not_linkable', run_id: null }, /has no run view/],
    ['an unreadable store', { state: 'unreadable', run_id: null }, /unknown whether it holds/],
    ['a newer answer', { state: 'archived', run_id: 'x' } as unknown as AlertFailedRun, /was not understood/],
  ])('%s: says why and links nothing for it', (_name, failed_run, why) => {
    show(alert({ failed_run }));
    const row = screen.getByTestId('evidence-ref-failed-run');
    expect(row).toHaveTextContent(why);
    expect(within(row).queryByRole('link')).toBeNull();
    expect(screen.queryByTestId('evidence-ref-failed-evidence')).toBeNull();
  });

  it('a server that does not serve runs shows that instead of the link', () => {
    render(
      <EvidenceLinks
        refs={alertEvidenceRefs(alert(), 'run-claimed')}
        capabilities={{ runs: { state: 'not-served', serverVersion: '0.100.0', dashboardVersion: '0.110.0' } }}
      />,
    );
    const row = screen.getByTestId('evidence-ref-failed-run');
    expect(within(row).queryByRole('link')).toBeNull();
    expect(within(row).getByRole('note')).toHaveTextContent('Not available here: Run Explorer');
  });

  it('adds nothing to an alert that is not about a capsule', () => {
    show(alert({ event_type: 'ops.quota.breached', capsule_dir: null, claimed_run_id: null, failed_run: null }));
    expect(screen.queryByTestId('evidence-ref-failed-run')).toBeNull();
  });

  it('the panel does not say "no run linked" when only the failed capsule is linked', () => {
    render(<TriagePanel model={alertTriage(alert({ claimed_run_id: null }))} onClose={() => {}} loadRun={vi.fn()} />);
    expect(screen.queryByText(/No run linked/)).toBeNull();
    expect(screen.getByRole('link', { name: /^Open the failed capsule: / })).toBeInTheDocument();
  });
});
