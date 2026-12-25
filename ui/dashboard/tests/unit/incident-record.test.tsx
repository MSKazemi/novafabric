/**
 * The full record of one incident in the dashboard: what `nova incident status <id>`
 * prints. Every reporting deadline with its basis, not only the nearest one, and for
 * any incident, also one that the loaded list does not hold.
 */
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import type { IncidentView } from '@/lib/api';

const incidentList = vi.fn();
const incidentGet = vi.fn();

vi.mock('@/lib/api', async (orig) => {
  const real = await orig<typeof import('@/lib/api')>();
  return {
    ...real,
    api: {
      ...real.api,
      incidentList: (...a: unknown[]) => incidentList(...a),
      incidentGet: (...a: unknown[]) => incidentGet(...a),
      incidentTransition: vi.fn(),
      incidentExport: vi.fn(),
      getRun: vi.fn(() => new Promise(() => {})),
    },
  };
});

import IncidentsTab from '@/components/dashboard/tabs/IncidentsTab';
import TriagePanel from '@/components/dashboard/triage/TriagePanel';
import { alertTriage, incidentTriage, obligationLabel } from '@/components/dashboard/triage/triageModel';
import { ServeApiError } from '@/lib/api';

const NOW = Date.parse('2026-12-10T12:00:00Z');

const STANDARD = {
  obligation: 'art73_2_standard',
  basis: 'Art. 73(2) — standard serious incident: report no later than 15 days after awareness',
  anchor: '2026-12-01T10:00:00+00:00',
  deadline: '2026-12-16T10:00:00+00:00',
  days_remaining: 5,
  overdue: false,
};
const WIDESPREAD = {
  obligation: 'art73_3_widespread_or_critical_infra',
  basis:
    'Art. 73(3) — widespread infringement or serious incident affecting critical infrastructure: no later than 2 days after awareness',
  anchor: '2026-12-01T10:00:00+00:00',
  deadline: '2026-12-03T10:00:00+00:00',
  days_remaining: -8,
  overdue: true,
};

const open: IncidentView = {
  id: 'inc-0123abcd4567',
  title: 'Outage of a critical infrastructure model',
  classification: 'critical infrastructure outage',
  severity: 'high',
  status: 'open',
  occurred_at: '2026-12-01T09:00:00+00:00',
  aware_at: '2026-12-01T10:00:00+00:00',
  run_ids: ['run-a'],
  attestation_ref: 'att-77',
  deadlines: [WIDESPREAD, STANDARD],
  nearest_deadline: WIDESPREAD.deadline,
  nearest_obligation: WIDESPREAD.obligation,
};

const record = (inc: IncidentView) => incidentTriage(inc, NOW).record!;
const fieldOf = (inc: IncidentView, label: string) => record(inc).fields.find((f) => f.label === label)!;

describe('the record of an incident, as the command prints it', () => {
  it('has the fields of the command, in its order', () => {
    expect(record(open).fields.map((f) => f.label)).toEqual([
      'Id', 'Title', 'Classification', 'Severity', 'Status', 'Occurred', 'Aware', 'Linked runs', 'Attestation',
    ]);
    expect(fieldOf(open, 'Id').value).toBe('inc-0123abcd4567');
    expect(fieldOf(open, 'Classification').value).toBe('critical infrastructure outage');
    expect(fieldOf(open, 'Linked runs').value).toBe('run-a');
    expect(fieldOf(open, 'Attestation').value).toBe('att-77');
  });

  it('says that the clock uses the time of occurrence when no awareness time is set', () => {
    const aware = fieldOf({ ...open, aware_at: null }, 'Aware');
    expect(aware.value).toBe('Not set');
    expect(aware.note).toBe('The clock uses the time of occurrence.');
    expect(fieldOf(open, 'Aware').note).toBeUndefined();
  });

  it('says none for no linked run and no attestation, never an empty value', () => {
    const bare = { ...open, run_ids: [], attestation_ref: null };
    expect(fieldOf(bare, 'Linked runs').value).toBe('None');
    expect(fieldOf(bare, 'Attestation').value).toBe('None');
    expect(fieldOf({ ...open, attestation_ref: undefined }, 'Attestation').value).toBe('None');
  });

  it('lists every deadline in the order of the server, with its basis', () => {
    const rows = record(open).deadlines;
    expect(rows.map((d) => d.obligation)).toEqual([
      'Art. 73(3) widespread or critical infrastructure',
      'Art. 73(2) standard',
    ]);
    expect(rows.map((d) => d.basis)).toEqual([WIDESPREAD.basis, STANDARD.basis]);
    expect(rows.map((d) => d.due)).toEqual([WIDESPREAD.deadline, STANDARD.deadline]);
  });

  it('counts an open incident against the clock of the page, not the time of the read', () => {
    const [late, coming] = record(open).deadlines;
    expect(late.state).toBe('Overdue by 7d 2h');
    expect(late.overdue).toBe(true);
    expect(coming.state).toBe('Due in 5d 22h');
    expect(coming.overdue).toBe(false);
    // An hour after the standard deadline: the page says overdue though the read said 5 days left.
    const later = incidentTriage(open, Date.parse('2026-12-16T11:00:00Z')).record!.deadlines[1];
    expect(later.state).toBe('Overdue by 1h 0m');
    expect(later.overdue).toBe(true);
  });

  it('does not count down for an incident that is not open: it says what the record says about the report', () => {
    const reported = record({ ...open, status: 'reported' }).deadlines;
    expect(reported.map((d) => d.state)).toEqual(['Report filed', 'Report filed']);
    expect(reported.every((d) => d.overdue === false)).toBe(true);
    const closedUnmarked = record({
      ...open,
      status: 'closed',
      history: [{ kind: 'status', from_value: 'open', to_value: 'closed', at: '2026-12-05T10:00:00+00:00' }],
    }).deadlines;
    expect(closedUnmarked[0].state).toBe('Closed, not marked reported');
    const closedNoHistory = record({ ...open, status: 'closed', history: [] }).deadlines;
    expect(closedNoHistory[0].state).toBe('Closed, filing unknown');
  });

  it('says that no deadline was computed, instead of an empty table', () => {
    expect(record({ ...open, deadlines: [] }).deadlines).toEqual([]);
  });

  it('names an obligation it does not know by its own value', () => {
    expect(obligationLabel('art73_2_standard')).toBe('Art. 73(2) standard');
    expect(obligationLabel('art73_4_death')).toBe('Art. 73(4) death');
    expect(obligationLabel('art99_new_rule')).toBe('art99_new_rule');
  });

  it('an alert has no incident record', () => {
    const alert = alertTriage({
      id: 'E-1', timestamp: '2026-12-01T10:00:00Z', event_type: 'ops.quota.breached', severity: 'critical',
      subject: 'quota:capsules', outcome: 'emitted', endpoint_id: null, attempts: 0,
    });
    expect(alert.record).toBeNull();
  });
});

describe('the record in the triage panel', () => {
  afterEach(cleanup);

  it('shows the fields and one row per deadline, with the note that it is not legal advice', () => {
    render(<TriagePanel model={incidentTriage(open, NOW)} onClose={() => {}} loadRun={() => new Promise(() => {})} />);
    const section = screen.getByRole('region', { name: 'Record and reporting deadlines' });
    expect(within(section).getByText('critical infrastructure outage')).toBeTruthy();
    expect(within(section).getByText('att-77')).toBeTruthy();
    const table = within(section).getByRole('table', { name: 'Reporting deadlines of inc-0123abcd4567' });
    expect(within(table).getAllByRole('columnheader').map((h) => h.textContent)).toEqual([
      'Obligation and basis', 'Due', 'State',
    ]);
    const rows = within(table).getAllByRole('row').slice(1);
    expect(rows.length).toBe(2);
    expect(rows[0].textContent).toContain('Art. 73(3) widespread or critical infrastructure');
    expect(rows[0].textContent).toContain('Overdue by 7d 2h');
    expect(rows[0].textContent).toContain(WIDESPREAD.basis);
    expect(rows[1].textContent).toContain('Due in 5d 22h');
    expect(within(section).getByText(/operational aids, not legal advice/)).toBeTruthy();
  });

  it('says in words that an overdue deadline is overdue, not by colour alone', () => {
    render(<TriagePanel model={incidentTriage(open, NOW)} onClose={() => {}} loadRun={() => new Promise(() => {})} />);
    const table = screen.getByRole('table', { name: 'Reporting deadlines of inc-0123abcd4567' });
    expect(within(table).getByText('Overdue by 7d 2h')).toBeTruthy();
  });

  it('says that no deadline was computed when the record has none', () => {
    render(
      <TriagePanel model={incidentTriage({ ...open, deadlines: [] }, NOW)} onClose={() => {}} loadRun={() => new Promise(() => {})} />,
    );
    const section = screen.getByRole('region', { name: 'Record and reporting deadlines' });
    expect(within(section).getByText('The server computed no reporting deadline for this record.')).toBeTruthy();
    expect(within(section).queryByRole('table')).toBeNull();
  });
});

describe('opening an incident by its id', () => {
  const listed: IncidentView = { ...open, id: 'inc-listed', title: 'Listed incident' };
  const old: IncidentView = { ...open, id: 'inc-old', title: 'Older incident', status: 'reported' };

  function deferred<T>() {
    let resolve!: (value: T) => void;
    let reject!: (reason: unknown) => void;
    const promise = new Promise<T>((res, rej) => {
      resolve = res;
      reject = rej;
    });
    return { promise, resolve, reject };
  }

  beforeEach(() => {
    incidentList.mockReset();
    incidentGet.mockReset();
    incidentList.mockResolvedValue({ ok: true, incidents: [listed], truncated: true, total: 40 });
    window.history.replaceState({}, '', '/?tab=incidents');
    vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockReturnValue(600);
    vi.spyOn(HTMLElement.prototype, 'clientWidth', 'get').mockReturnValue(1024);
    vi.spyOn(HTMLElement.prototype, 'offsetHeight', 'get').mockReturnValue(40);
  });
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  const openById = async (id: string) => {
    fireEvent.change(await screen.findByLabelText('Incident id'), { target: { value: id } });
    fireEvent.click(screen.getByRole('button', { name: 'Open record' }));
  };
  const panelTitle = (title: string) => screen.findByRole('dialog', { name: new RegExp(title) });

  it('an id in the address that the list does not hold is read from the server and opened', async () => {
    incidentGet.mockResolvedValue({ ok: true, incident: old });
    window.history.replaceState({}, '', '/?tab=incidents&incident=inc-old');
    render(<IncidentsTab />);
    expect(await panelTitle('Older incident')).toBeTruthy();
    expect(incidentGet).toHaveBeenCalledWith('inc-old');
    expect(screen.getByRole('table', { name: 'Reporting deadlines of inc-old' })).toBeTruthy();
    // The address no longer asks for it, so closing the panel does not open it again.
    expect(new URLSearchParams(window.location.search).get('incident')).toBeNull();
  });

  it('an id in the address that the list holds opens from the list, with no second request', async () => {
    window.history.replaceState({}, '', '/?tab=incidents&incident=inc-listed');
    render(<IncidentsTab />);
    expect(await panelTitle('Listed incident')).toBeTruthy();
    expect(incidentGet).not.toHaveBeenCalled();
  });

  it('the field opens a listed incident at once and reads another one from the server', async () => {
    incidentGet.mockResolvedValue({ ok: true, incident: old });
    render(<IncidentsTab />);
    await openById(' inc-listed ');
    expect(await panelTitle('Listed incident')).toBeTruthy();
    expect(incidentGet).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: 'Close' }));
    await openById('inc-old');
    expect(await panelTitle('Older incident')).toBeTruthy();
    expect(incidentGet).toHaveBeenCalledWith('inc-old');
  });

  it('the field is off until an id is typed', async () => {
    render(<IncidentsTab />);
    await screen.findByLabelText('Incident id');
    expect(screen.getByRole('button', { name: 'Open record' })).toHaveProperty('disabled', true);
  });

  it('an unknown id says that no incident has it, and opens nothing', async () => {
    incidentGet.mockResolvedValue({ ok: false, error: 'incident not found: inc-nope' });
    render(<IncidentsTab />);
    await openById('inc-nope');
    const note = await screen.findByTestId('incident-open-failure');
    expect(note.textContent).toContain('No incident was opened for the id inc-nope');
    expect(note.textContent).toContain('incident not found: inc-nope');
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it('a refused read says that the token may not read it, not that it does not exist', async () => {
    incidentGet.mockRejectedValue(new ServeApiError(403, 'scope read is required'));
    render(<IncidentsTab />);
    await openById('inc-old');
    const note = await screen.findByTestId('incident-open-failure');
    expect(note.textContent).toContain('This token may not read incident inc-old');
    expect(note.textContent).not.toContain('No incident was opened');
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it('a failed read says that it failed, with the reason', async () => {
    incidentGet.mockRejectedValue(new ServeApiError(500, 'store is locked'));
    render(<IncidentsTab />);
    await openById('inc-old');
    const note = await screen.findByTestId('incident-open-failure');
    expect(note.textContent).toContain('Incident inc-old could not be read');
    expect(note.textContent).toContain('store is locked');
  });

  it('drops the answer for an id that was asked before the newest one', async () => {
    const first = deferred<{ ok: boolean; incident?: IncidentView }>();
    incidentGet.mockReturnValueOnce(first.promise);
    incidentGet.mockResolvedValueOnce({ ok: true, incident: { ...old, id: 'inc-second', title: 'Second incident' } });
    render(<IncidentsTab />);
    await openById('inc-old');
    await waitFor(() => expect(incidentGet).toHaveBeenCalledTimes(1));
    await openById('inc-second');
    expect(await panelTitle('Second incident')).toBeTruthy();
    await act(async () => {
      first.resolve({ ok: true, incident: old });
    });
    expect(screen.getByRole('dialog', { name: /Second incident/ })).toBeTruthy();
    expect(screen.queryByRole('dialog', { name: /Older incident/ })).toBeNull();
  });
});
