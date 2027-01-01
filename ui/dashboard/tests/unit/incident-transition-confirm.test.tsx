/**
 * Issue #276 — moving an incident forward shows what it will do and asks first. The status
 * only moves forward, so nothing is sent until the operator confirms; the server stays the
 * authority, and its refusal is shown as it was given.
 */
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import type { IncidentView } from '@/lib/api';

const incidentList = vi.fn();
const incidentTransition = vi.fn();

vi.mock('@/lib/api', async (orig) => ({
  ...(await orig<typeof import('@/lib/api')>()),
  api: {
    incidentList: (...a: unknown[]) => incidentList(...a),
    incidentTransition: (...a: unknown[]) => incidentTransition(...a),
    incidentExport: vi.fn(),
  },
}));

import IncidentsTab from '@/components/dashboard/tabs/IncidentsTab';
import { transitionPreview } from '@/components/dashboard/incidents/transitionPreview';
import { ToastProvider } from '@/lib/ToastContext';

const incident = (over: Partial<IncidentView> = {}): IncidentView => ({
  id: 'inc-1',
  title: 'Model leaked data',
  classification: 'privacy',
  severity: 'high',
  status: 'open',
  occurred_at: '2026-12-01T10:00:00+00:00',
  aware_at: null,
  run_ids: [],
  deadlines: [],
  ...over,
});

const listOf = (i: IncidentView) => ({ ok: true, count: 1, incidents: [i] });

describe('transitionPreview (pure)', () => {
  it('names the change, the request, and the closest command without overstating it', () => {
    const p = transitionPreview(incident(), 'reported');
    expect(p.title).toBe('Mark incident reported?');
    expect(p.change).toBe('open → reported');
    expect(p.request).toBe(
      'POST /api/incidents/inc-1/transition {"to_status":"reported","from_status":"open"}',
    );
    expect(p.command).toBe('nova incident export inc-1 --format aim');
    expect(p.commandNote).toMatch(/writes the report file/);
    expect(p.effect).toMatch(/nothing is sent/i);
  });

  it('invents no command for closing', () => {
    const p = transitionPreview(incident({ status: 'reported' }), 'closed');
    expect(p.title).toBe('Close incident?');
    expect(p.command).toBeNull();
    expect(p.commandNote).toMatch(/no `nova` command closes an incident/i);
  });

  it('quotes an id and escapes a path that a shell or URL would read differently', () => {
    const p = transitionPreview(incident({ id: "inc 1';x" }), 'reported');
    expect(p.command).toBe(`nova incident export 'inc 1'\\'';x' --format aim`);
    expect(p.request).toContain("/api/incidents/inc%201'%3Bx/transition");
  });
});

describe('IncidentsTab transition confirm', () => {
  beforeEach(() => {
    incidentList.mockReset().mockResolvedValue(listOf(incident()));
    incidentTransition.mockReset().mockResolvedValue({ ok: true, incident: incident({ status: 'reported' }) });
    // DataTable is virtualized: give the scroller and rows a size in jsdom.
    vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockReturnValue(600);
    vi.spyOn(HTMLElement.prototype, 'clientWidth', 'get').mockReturnValue(1024);
    vi.spyOn(HTMLElement.prototype, 'offsetHeight', 'get').mockReturnValue(40);
  });
  afterEach(() => { vi.restoreAllMocks(); });

  const openDialog = async () => {
    fireEvent.click(await screen.findByRole('button', { name: '→ reported' }));
    return screen.getByRole('dialog', { name: 'Mark incident reported?' });
  };

  it('previews and sends nothing until confirmed', async () => {
    render(<IncidentsTab />);
    const dialog = await openDialog();
    expect(dialog).toHaveTextContent('Model leaked data');
    expect(dialog).toHaveTextContent('open → reported');
    expect(dialog).toHaveTextContent('cannot be undone');
    expect(dialog).toHaveTextContent('operate scope');
    expect(dialog).toHaveTextContent('POST /api/incidents/inc-1/transition');
    expect(dialog).toHaveTextContent('nova incident export inc-1 --format aim');
    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }));
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(incidentTransition).not.toHaveBeenCalled();
  });

  it('sends exactly one request on confirm', async () => {
    render(<IncidentsTab />);
    fireEvent.click(within(await openDialog()).getByRole('button', { name: 'Mark reported' }));
    await waitFor(() => expect(incidentTransition).toHaveBeenCalledWith('inc-1', 'reported', 'open'));
    expect(incidentTransition).toHaveBeenCalledTimes(1);
  });

  it('announces the start of a confirmed change', async () => {
    incidentTransition.mockReturnValue(new Promise(() => {}));
    render(<ToastProvider><IncidentsTab /></ToastProvider>);
    fireEvent.click(within(await openDialog()).getByRole('button', { name: 'Mark reported' }));
    expect(screen.getByTestId('announcer')).toHaveTextContent('Mark reported: in progress.');
  });

  it.each([
    ['an in-band refusal', () => incidentTransition.mockResolvedValue({ ok: false, error: 'invalid lifecycle transition closed -> reported' }), 'invalid lifecycle transition'],
    ['a denied request', () => incidentTransition.mockRejectedValue(new Error("requires scope 'operate'")), "requires scope 'operate'"],
  ])('%s is shown and the list is read again', async (_name, refuse, message) => {
    refuse();
    render(<IncidentsTab />);
    fireEvent.click(within(await openDialog()).getByRole('button', { name: 'Mark reported' }));
    expect(await screen.findByTestId('transition-error')).toHaveTextContent(`Status not changed: ${message}`);
    await waitFor(() => expect(incidentList).toHaveBeenCalledTimes(2));
  });
});
