/**
 * Accessibility contracts for the views added after the first #280 slice: the Run
 * Explorer events view, the replay workspace and the alert/incident triage panel
 * (the lineage explorer's are in lineage-explorer.test.tsx and
 * lineage-overview-graph-a11y.test.tsx).
 *
 * Each block pins one defect that was fixed:
 * - a status dot named on a plain <span>, so screen readers got only its colour (1.1.1, 1.4.1);
 * - buttons and links whose accessible name did not contain their visible text (2.5.3);
 * - linked-run loads in the triage panel whose outcome was never announced (4.1.3).
 */
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import StatusPill from '@/components/ui/primitives/StatusPill';
import EventInspector from '@/components/dashboard/tabs/runs/EventInspector';
import ModeCard from '@/components/replay/ModeCard';
import { REPLAY_MODES } from '@/components/replay/modes';
import TriagePanel, { loadSummary } from '@/components/dashboard/triage/TriagePanel';
import { alertTriage, incidentTriage } from '@/components/dashboard/triage/triageModel';
import { ServeApiError, type AlertRow, type FullCapsule, type IncidentView } from '@/lib/api';

describe('status dot (WCAG 1.1.1, 1.4.1)', () => {
  it('exposes the status as the name of an image, not only as a colour', () => {
    render(<StatusPill status="failure" variant="dot" />);
    expect(screen.getByRole('img', { name: 'Status: failure' })).toBeInTheDocument();
  });

  it('says "unknown" for a missing status', () => {
    render(<StatusPill status={null} variant="dot" />);
    expect(screen.getByRole('img', { name: 'Status: unknown' })).toBeInTheDocument();
  });

  it('keeps the labelled pill as text, with its dot decorative', () => {
    render(<StatusPill status="success" />);
    expect(screen.getByText('success')).toBeInTheDocument();
    expect(screen.queryByRole('img')).toBeNull();
  });

  it('names the selected event\'s status in the event detail heading', () => {
    const capsule = {
      run_id: 'R1', capsule_path: '/c/R1', manifest: { run_id: 'R1' },
      trace: [], lineage: [], assets: [], inputs: [], outputs: [], model_calls: [],
      tool_calls: [{ tool_call_id: 'T1', started_at: '2026-11-27T10:00:00Z', status: 'timeout', tool_name: 'send_email' }],
    } as unknown as FullCapsule;
    render(<EventInspector capsule={capsule} />);
    const detail = screen.getByRole('region', { name: 'Event detail' });
    expect(within(detail).getByRole('img', { name: 'Status: failure' })).toBeInTheDocument();
  });
});

describe('replay mode card (WCAG 2.5.3)', () => {
  const forensic = REPLAY_MODES.find(m => m.id === 'forensic')!;
  const props = {
    mode: forensic,
    command: 'nova replay /runs/R1 --mode forensic',
    checkCommand: null,
    summary: null,
    onCopy: () => {},
  };

  it('starts the name of the start button with its visible text, and Enter opens the confirm flow', async () => {
    const user = userEvent.setup();
    const onStart = vi.fn();
    render(<ul><ModeCard {...props} onStart={onStart} /></ul>);
    const button = screen.getByRole('button', { name: /^Run in dashboard/ });
    expect(button).toHaveTextContent('Run in dashboard…');
    expect(button).toHaveAccessibleName('Run in dashboard: Forensic (asks for confirmation)');
    button.focus();
    await user.keyboard('{Enter}');
    expect(onStart).toHaveBeenCalledTimes(1);
  });

  it('does the same for the refused start button and describes why', () => {
    render(<ul><ModeCard {...props} onStart={() => {}} startBlockedReason="Not permitted: needs the admin scope." /></ul>);
    const button = screen.getByRole('button', { name: 'Run in dashboard: Forensic (not permitted)' });
    expect(button).toBeDisabled();
    expect(button).toHaveAccessibleDescription('Not permitted: needs the admin scope.');
  });

  it('starts every copy button\'s name with "Copy"', () => {
    render(<ul><ModeCard {...props} onStart={null} /></ul>);
    for (const b of screen.getAllByRole('button')) expect(b).toHaveAccessibleName(/^Copy/);
  });
});

const sealAlert: AlertRow = {
  id: 'EVT-SEAL',
  timestamp: '2026-11-20T10:00:00+00:00',
  event_type: 'ops.seal.verify_failed',
  severity: 'critical',
  subject: 'capsule:3f2a',
  outcome: 'delivered',
  endpoint_id: 'webhook-1',
  attempts: 2,
  capsule_dir: '/data/capsules/3f2a',
  claimed_run_id: 'run-1',
};

const incident: IncidentView = {
  id: 'inc-abc',
  title: 'Wrong refund approved',
  classification: 'financial_harm',
  severity: 'high',
  status: 'reported',
  occurred_at: '2026-11-01T08:00:00+00:00',
  aware_at: '2026-11-01T09:00:00+00:00',
  created_at: '2026-11-01T09:30:00+00:00',
  history: [],
  run_ids: ['run-a', 'run-b'],
  deadlines: [],
};

function capsule(runId: string): FullCapsule {
  return {
    run_id: runId,
    capsule_path: `/data/capsules/${runId}`,
    manifest: { run_id: runId, status: 'success' },
    trace: [], model_calls: [], tool_calls: [], lineage: [], assets: [], inputs: [], outputs: [],
  };
}

describe('triage panel (WCAG 2.5.3, 4.1.3)', () => {
  it('starts the claimed-run link\'s name with its visible text', () => {
    render(<TriagePanel model={alertTriage(sealAlert)} onClose={() => {}} loadRun={vi.fn()} />);
    const link = screen.getByRole('link', { name: /^Open claimed run \(unverified\)/ });
    expect(link).toHaveTextContent('Open claimed run (unverified)');
    expect(link).toHaveAccessibleName('Open claimed run (unverified): run-1, in the Runs tab');
  });

  it('announces the outcome of the linked-run loads through one status region', async () => {
    const loadRun = vi.fn(async (id: string) => {
      if (id === 'run-b') throw new ServeApiError(403, 'forbidden');
      return capsule(id);
    });
    render(<TriagePanel model={incidentTriage(incident)} onClose={() => {}} loadRun={loadRun} />);
    const section = screen.getByRole('region', { name: 'Linked runs' });
    const status = within(section).getByRole('status');
    expect(status).toHaveTextContent('Loading 2 linked runs…');
    await waitFor(() => expect(status).toHaveTextContent('Loaded 1 of 2 linked runs; 1 could not be loaded.'));
    // The per-run lines are not live regions of their own, so nothing is announced twice.
    expect(within(section).getAllByRole('status')).toHaveLength(1);
    expect(section.querySelectorAll('[aria-live]')).toHaveLength(0);
  });

  it('has no status region when the record links no run', () => {
    render(<TriagePanel model={alertTriage(sealAlert)} onClose={() => {}} loadRun={vi.fn()} />);
    expect(screen.queryByTestId('triage-runs-status')).toBeNull();
  });

  it('summarises loads in words', () => {
    expect(loadSummary(['a'], { a: { state: 'loading' } })).toBe('Loading 1 linked run…');
    expect(loadSummary(['a', 'b'], {
      a: { state: 'ok', status: 'success', createdAt: null, capsulePath: null, capsuleAvailable: true },
      b: { state: 'ok', status: 'success', createdAt: null, capsulePath: null, capsuleAvailable: true },
    })).toBe('Loaded 2 of 2 linked runs.');
    expect(loadSummary(['a'], { a: { state: 'error', message: 'x', httpStatus: 404 } }))
      .toBe('Loaded 0 of 1 linked run; 1 could not be loaded.');
  });
});
