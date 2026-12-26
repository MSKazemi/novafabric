/**
 * Issue #276 — from an incident to the evidence of its linked runs, and back to the same incident.
 * An evidence link is offered only for a run the server returned with its capsule on disk: a refused,
 * missing or still loading run gets none. Following a link never claims anything was verified.
 */
import { fireEvent, render, screen, within } from '@testing-library/react';
import { afterAll, beforeAll, beforeEach, describe, expect, it } from 'vitest';

import TriagePanel from '@/components/dashboard/triage/TriagePanel';
import { alertTriage, incidentTriage } from '@/components/dashboard/triage/triageModel';
import { ServeApiError, type AlertRow, type FullCapsule, type IncidentView } from '@/lib/api';

const incident: IncidentView = {
  id: 'inc-abc',
  title: 'Wrong refund approved',
  classification: 'financial_harm',
  severity: 'high',
  status: 'open',
  occurred_at: '2026-11-01T08:00:00+00:00',
  aware_at: null,
  run_ids: ['run-a', 'run-b'],
  deadlines: [],
};

function capsule(runId: string, extra: Partial<FullCapsule> = {}): FullCapsule {
  return {
    run_id: runId,
    capsule_path: `/data/capsules/${runId}`,
    manifest: { run_id: runId, status: 'success' },
    trace: [], model_calls: [], tool_calls: [], lineage: [], assets: [], inputs: [], outputs: [],
    ...extra,
  };
}

const served = { runs: { state: 'available' } } as const;
const EVIDENCE = /^Open Integrity checks of run /;

function card(runId: string): HTMLElement {
  return screen.getByRole('link', { name: `Open run ${runId} in the Runs tab` }).closest('li') as HTMLElement;
}

/** Runs after React's handlers: keeps jsdom from trying to navigate. */
const stay = (e: Event) => e.preventDefault();
beforeAll(() => window.addEventListener('click', stay));
afterAll(() => window.removeEventListener('click', stay));
beforeEach(() => window.history.replaceState({}, '', '/dashboard/?tab=incidents'));

describe('evidence of an incident’s linked runs', () => {
  it('links the Integrity view of each run the server returned, and claims no verification', async () => {
    render(
      <TriagePanel model={incidentTriage(incident)} onClose={() => {}} capabilities={served}
        loadRun={async (id) => capsule(id)} />,
    );
    const link = await screen.findByRole('link', { name: 'Open Integrity checks of run run-a' });
    const params = new URL(link.getAttribute('href') as string, 'http://x').searchParams;
    expect(Object.fromEntries(params)).toEqual({ tab: 'runs', run: 'run-a', view: 'integrity' });
    expect(link).toHaveTextContent('Open Integrity checks');
    expect(card('run-a')).toHaveTextContent('Nothing is verified until you press Verify there.');
    expect(await screen.findByRole('link', { name: 'Open Integrity checks of run run-b' })).toBeInTheDocument();
  });

  it('offers none for a run the server refused, or while a run is loading', async () => {
    render(
      <TriagePanel model={incidentTriage(incident)} onClose={() => {}} capabilities={served}
        loadRun={(id) => (id === 'run-a'
          ? Promise.reject(new ServeApiError(403, 'run belongs to another tenant'))
          : new Promise<FullCapsule>(() => {}))} />,
    );
    expect(await within(card('run-a')).findByText(/the server refused access to this run/)).toBeInTheDocument();
    expect(card('run-b')).toHaveTextContent('Loading run…');
    expect(screen.queryByRole('link', { name: EVIDENCE })).toBeNull();
  });

  it('offers none when the capsule directory is missing, and says why', async () => {
    render(
      <TriagePanel model={incidentTriage({ ...incident, run_ids: ['run-a'] })} onClose={() => {}} capabilities={served}
        loadRun={async (id) => capsule(id, { capsule_available: false })} />,
    );
    expect(await screen.findByText(/No Integrity checks to open/)).toBeInTheDocument();
    expect(screen.queryByRole('link', { name: EVIDENCE })).toBeNull();
  });

  it('says why instead of linking when the server does not serve the run views', async () => {
    render(
      <TriagePanel model={incidentTriage({ ...incident, run_ids: ['run-a'] })} onClose={() => {}}
        capabilities={{ runs: { state: 'not-served', serverVersion: '0.100.0', dashboardVersion: '0.110.0' } }}
        loadRun={async (id) => capsule(id)} />,
    );
    expect(await within(card('run-a')).findByRole('note')).toHaveTextContent(/Not available here: Run Explorer/);
    expect(screen.queryByRole('link', { name: EVIDENCE })).toBeNull();
  });
});

describe('coming back to the same incident', () => {
  const open = async () => {
    render(
      <TriagePanel model={incidentTriage(incident)} onClose={() => {}} capabilities={served}
        loadRun={async (id) => capsule(id)} />,
    );
    await screen.findByRole('link', { name: 'Open Integrity checks of run run-b' });
  };

  it.each([
    'Open Integrity checks of run run-a',
    'Open run run-a in the Runs tab',
    'Compare run-a and run-b in Diff',
  ])('"%s" leaves the incident in the history entry Back returns to', async (name) => {
    await open();
    fireEvent.click(screen.getByRole('link', { name }), { button: 0 });
    expect(window.location.search).toBe('?tab=incidents&incident=inc-abc');
  });

  it('a modified click opens elsewhere and leaves this address alone', async () => {
    await open();
    fireEvent.click(screen.getByRole('link', { name: 'Open Integrity checks of run run-a' }), { button: 0, ctrlKey: true });
    expect(window.location.search).toBe('?tab=incidents');
  });

  it('an alert panel writes no incident id', async () => {
    window.history.replaceState({}, '', '/dashboard/?tab=alerts');
    const alert: AlertRow = {
      id: 'EVT-SEAL', timestamp: '2026-11-20T10:00:00+00:00', event_type: 'ops.seal.verify_failed',
      severity: 'critical', subject: 'capsule:3f2a', outcome: 'emitted', endpoint_id: null, attempts: 0,
      claimed_run_id: 'run-1',
    };
    render(<TriagePanel model={alertTriage(alert)} onClose={() => {}} />);
    fireEvent.click(screen.getByRole('link', { name: 'Open in the Run Explorer (not verified): Run run-1' }), { button: 0 });
    expect(window.location.search).toBe('?tab=alerts');
  });
});
