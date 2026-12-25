/**
 * Issue #276 — "Open incident from this alert". The alert triage panel's one write:
 * it opens the Incidents tab's form in a dialog, with the alert's claimed run prefilled
 * and marked not verified. Alerts get no acknowledge / silence / assign action. The action
 * is disabled with the reason when the credential lacks the scope, and replaced by the
 * "not available here" state when the server does not serve incidents.
 */
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';

import OpenIncidentFromAlert, { openBlockedReason } from '@/components/dashboard/triage/OpenIncidentFromAlert';
import TriagePanel from '@/components/dashboard/triage/TriagePanel';
import { CLAIM_CAVEAT, alertTriage, incidentTriage } from '@/components/dashboard/triage/triageModel';
import type { AlertRow, IncidentOpenAccess, IncidentView } from '@/lib/api';
import type { CapabilityState } from '@/lib/featureGate';

const AVAILABLE: CapabilityState = { state: 'available' };
const PERMITTED: IncidentOpenAccess = { required_scope: 'operate', held_scope: 'admin', permitted: true };
const READ_ONLY: IncidentOpenAccess = { required_scope: 'operate', held_scope: 'read', permitted: false };
const CLAIM = { runId: 'run-1', caveat: CLAIM_CAVEAT };

const created: IncidentView = {
  id: 'inc-0123abcd4567',
  title: 'Alert ops.seal.verify_failed',
  classification: 'integrity_failure',
  severity: 'high',
  status: 'open',
  occurred_at: '2026-11-20T10:00:00+00:00',
  aware_at: null,
  run_ids: ['run-1'],
  deadlines: [],
};

function setup(over: Partial<Parameters<typeof OpenIncidentFromAlert>[0]> = {}) {
  const submit = vi.fn(async () => ({ ok: true, incident: created }));
  const loadAccess = vi.fn(async () => PERMITTED);
  render(
    <OpenIncidentFromAlert
      eventType="ops.seal.verify_failed"
      alertId="EVT-SEAL"
      claimedRun={CLAIM}
      capability={AVAILABLE}
      loadAccess={loadAccess}
      submit={submit}
      {...over}
    />,
  );
  return { submit, loadAccess };
}

const opener = () => screen.getByRole('button', { name: 'Open incident from this alert…' });

describe('Open incident from this alert', () => {
  it('opens the incident form in a dialog with the claimed run prefilled and marked not verified', async () => {
    const user = userEvent.setup();
    const { submit } = setup();
    await waitFor(() => expect(opener()).toBeEnabled());
    await user.click(opener());

    const dialog = screen.getByRole('dialog', { name: 'Open incident from this alert' });
    // Focus moves into the dialog, onto its first field.
    expect(within(dialog).getByLabelText('Title')).toHaveFocus();
    expect(within(dialog).getByLabelText('Title')).toHaveValue('Alert ops.seal.verify_failed');
    const run = within(dialog).getByLabelText('Linked run id (optional)');
    expect(run).toHaveValue('run-1');
    const note = within(dialog).getByRole('note', { name: 'Run claim, not verified' });
    expect(within(note).getByText('not verified')).toBeTruthy();
    expect(note.textContent).toMatch(/does not vouch for/);
    expect(run).toHaveAttribute('aria-describedby', note.id);

    await user.type(within(dialog).getByLabelText('Classification'), 'integrity_failure');
    await user.click(within(dialog).getByRole('button', { name: 'Open incident' }));

    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    expect(submit).toHaveBeenCalledWith({
      title: 'Alert ops.seal.verify_failed',
      classification: 'integrity_failure',
      severity: 'high',
      occurred_at: undefined,
      run_ids: ['run-1'],
    });
    expect(screen.getByRole('status')).toHaveTextContent('Opened incident inc-0123abcd4567.');
    expect(screen.getByRole('link', { name: 'Show it in Incidents' }).getAttribute('href')).toMatch(/\?tab=incidents$/);
    // Focus returns to the control that opened the dialog.
    expect(opener()).toHaveFocus();
  });

  it('Escape cancels without opening anything and returns focus to the opener', async () => {
    const user = userEvent.setup();
    const { submit } = setup();
    await waitFor(() => expect(opener()).toBeEnabled());
    await user.click(opener());
    expect(screen.getByRole('dialog')).toBeTruthy();
    await user.keyboard('{Escape}');
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(submit).not.toHaveBeenCalled();
    expect(opener()).toHaveFocus();
  });

  it('sends no run when the operator clears the unverified claim, and drops the claim note', async () => {
    const user = userEvent.setup();
    const { submit } = setup();
    await waitFor(() => expect(opener()).toBeEnabled());
    await user.click(opener());
    const dialog = screen.getByRole('dialog');
    await user.clear(within(dialog).getByLabelText('Linked run id (optional)'));
    expect(within(dialog).queryByRole('note', { name: 'Run claim, not verified' })).toBeNull();
    await user.type(within(dialog).getByLabelText('Classification'), 'x');
    await user.click(within(dialog).getByRole('button', { name: 'Open incident' }));
    await waitFor(() => expect(submit).toHaveBeenCalledTimes(1));
    expect(submit.mock.calls[0]).toEqual([expect.objectContaining({ run_ids: undefined })]);
  });

  it('refuses a run id that is not a plain id', async () => {
    const user = userEvent.setup();
    setup();
    await waitFor(() => expect(opener()).toBeEnabled());
    await user.click(opener());
    const dialog = screen.getByRole('dialog');
    const run = within(dialog).getByLabelText('Linked run id (optional)');
    await user.clear(run);
    await user.type(run, '../etc');
    await user.type(within(dialog).getByLabelText('Classification'), 'x');
    expect(run).toHaveAttribute('aria-invalid', 'true');
    expect(within(dialog).getByRole('button', { name: 'Open incident' })).toBeDisabled();
  });

  it('keeps the dialog open and says why when the server refuses', async () => {
    const user = userEvent.setup();
    const submit = vi.fn(async () => ({ ok: false, error: 'classification is required' }));
    setup({ submit });
    await waitFor(() => expect(opener()).toBeEnabled());
    await user.click(opener());
    const dialog = screen.getByRole('dialog');
    await user.type(within(dialog).getByLabelText('Classification'), 'x');
    await user.click(within(dialog).getByRole('button', { name: 'Open incident' }));
    expect(await within(dialog).findByRole('alert')).toHaveTextContent('The incident was not opened: classification is required');
    expect(screen.getByRole('dialog')).toBeTruthy();
  });

  it('prefills no run when the alert claims none', async () => {
    const user = userEvent.setup();
    setup({ claimedRun: null });
    await waitFor(() => expect(opener()).toBeEnabled());
    await user.click(opener());
    const dialog = screen.getByRole('dialog');
    expect(within(dialog).getByLabelText('Linked run id (optional)')).toHaveValue('');
    expect(within(dialog).queryByRole('note', { name: 'Run claim, not verified' })).toBeNull();
  });

  it('is disabled, with the reason, when the credential lacks the scope', async () => {
    setup({ loadAccess: vi.fn(async () => READ_ONLY) });
    await waitFor(() => expect(screen.getByText(/Not permitted/)).toBeTruthy());
    expect(opener()).toBeDisabled();
    expect(opener()).toHaveAccessibleDescription(
      'Not permitted: opening an incident needs the "operate" scope; this credential holds "read". `nova incident open` still works in a terminal on the server host.',
    );
  });

  it('shows the "not available here" state, and reads nothing, when the server does not serve incidents', () => {
    const { loadAccess } = setup({ capability: { state: 'not-served', serverVersion: '0.100.0', dashboardVersion: '0.110.0' } });
    const state = screen.getByTestId('feature-unavailable');
    expect(state).toHaveAccessibleName('Opening an incident: not available here');
    expect(state.textContent).toMatch(/nova incident open/);
    expect(screen.queryByRole('button', { name: /Open incident from this alert/ })).toBeNull();
    expect(loadAccess).not.toHaveBeenCalled();
  });

  it('offers the action when the scope cannot be read (the server still decides)', async () => {
    setup({ loadAccess: vi.fn(async () => { throw new Error('boom'); }) });
    await waitFor(() => expect(opener()).toBeEnabled());
    setup({ loadAccess: vi.fn(async () => null) });
    await waitFor(() => expect(screen.getAllByRole('button', { name: 'Open incident from this alert…' })[1]).toBeEnabled());
  });

  it('says the alert itself is acknowledged, silenced or assigned in the alert receiver', () => {
    setup();
    expect(screen.getByTestId('triage-open-incident').textContent).toMatch(
      /Acknowledging, silencing or\s+assigning the alert itself is done in your alert receiver, not here\./,
    );
    expect(screen.queryByRole('button', { name: /acknowledge|silence|assign/i })).toBeNull();
  });

  it('words the blocked reason from the server\'s answer', () => {
    expect(openBlockedReason(PERMITTED)).toBeNull();
    expect(openBlockedReason(null)).toBeNull();
    expect(openBlockedReason({ required_scope: null, held_scope: null, permitted: false })).toMatch(
      /needs a scope this server does not report; this credential holds no recognised scope/,
    );
  });
});

describe('TriagePanel offers it on alerts only', () => {
  const alert: AlertRow = {
    id: 'E-Q',
    timestamp: '2026-11-20T09:00:00.000000Z',
    event_type: 'ops.quota.breached',
    severity: 'critical',
    subject: 'quota:capsules',
    outcome: 'emitted',
    endpoint_id: null,
    attempts: 0,
  };

  it('renders the section on an alert', () => {
    render(<TriagePanel model={alertTriage(alert)} onClose={() => {}} loadRun={vi.fn()} />);
    expect(screen.getByTestId('triage-open-incident')).toBeTruthy();
    expect(screen.getByText(/the only record it can change is a new incident you open from it/)).toBeTruthy();
  });

  it('does not render it on an incident', () => {
    render(<TriagePanel model={incidentTriage({ ...created, run_ids: [] })} onClose={() => {}} loadRun={vi.fn()} />);
    expect(screen.queryByTestId('triage-open-incident')).toBeNull();
    expect(screen.getByText(/Read-only: nothing on this panel runs a command or changes a record\./)).toBeTruthy();
  });
});
