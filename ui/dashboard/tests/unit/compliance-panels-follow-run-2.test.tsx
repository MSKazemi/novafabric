/**
 * Compliance panels (C2PA, GDPR RoPA, tool permission events, NIS2): a result or an error
 * stayed on screen after the run field changed, without saying which run it was for —
 * one capsule's manifest, RoPA entry, events (or "none recorded") or NIS2 report sat under
 * another run's ID. Each result now names its run and shows only while the field names
 * that run.
 */
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import type { ComponentType } from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const exportC2pa = vi.fn();
const exportRopa = vi.fn();
const getToolPermissionEvents = vi.fn();
const exportNis2 = vi.fn();

vi.mock('@/lib/api', async (orig) => ({
  ...(await orig<typeof import('@/lib/api')>()),
  api: {
    exportC2pa: (...a: unknown[]) => exportC2pa(...a),
    exportRopa: (...a: unknown[]) => exportRopa(...a),
    getToolPermissionEvents: (...a: unknown[]) => getToolPermissionEvents(...a),
    exportNis2: (...a: unknown[]) => exportNis2(...a),
  },
}));

import C2paExportPanel from '@/components/dashboard/tabs/compliance/C2paExportPanel';
import RoPAExportPanel from '@/components/dashboard/tabs/compliance/RoPAExportPanel';
import ToolPermissionPanel from '@/components/dashboard/tabs/compliance/ToolPermissionPanel';
import NIS2Panel from '@/components/dashboard/tabs/compliance/NIS2Panel';

type Case = {
  name: string;
  Panel: ComponentType<{ runIds: string[] }>;
  mock: ReturnType<typeof vi.fn>;
  runLabel: string;
  button: string;
  /** Fill any other required field before the button is enabled. */
  prepare?: () => void;
  result: (runId: string) => unknown;
};

const CASES: Case[] = [
  {
    name: 'C2paExportPanel', Panel: C2paExportPanel, mock: exportC2pa,
    runLabel: 'Run ID', button: 'Export C2PA Manifest',
    result: (run_id) => ({ ok: true, run_id, manifest: {}, note: '' }),
  },
  {
    name: 'RoPAExportPanel', Panel: RoPAExportPanel, mock: exportRopa,
    runLabel: 'Run ID', button: 'Export RoPA',
    result: (run_id) => ({ ok: true, run_id, completeness: 'complete', missing_fields: [], document: {} }),
  },
  {
    name: 'ToolPermissionPanel', Panel: ToolPermissionPanel, mock: getToolPermissionEvents,
    runLabel: 'Capsule run ID', button: 'Load',
    result: () => ({ events: [] }),
  },
  {
    name: 'NIS2Panel', Panel: NIS2Panel, mock: exportNis2,
    runLabel: 'Capsule run ID', button: 'Export',
    prepare: () => fireEvent.change(screen.getByLabelText('Incident ID'), { target: { value: 'INC-1' } }),
    result: () => ({ ok: true, missing_fields: 0 }),
  },
];

beforeEach(() => {
  for (const c of CASES) c.mock.mockReset();
  try { localStorage.clear(); } catch { /* jsdom */ }
});

describe.each(CASES)('$name follows the run field', ({ Panel, mock, runLabel, button, prepare, result }) => {
  it('names the run on the result and hides it when the field names another run', async () => {
    mock.mockImplementation(async (runId: string) => result(runId));
    render(<Panel runIds={[]} />);
    const input = screen.getByLabelText(runLabel);
    prepare?.();
    fireEvent.change(input, { target: { value: 'run-A' } });
    fireEvent.click(screen.getByRole('button', { name: button }));
    await waitFor(() => expect(mock).toHaveBeenCalled());
    expect(mock.mock.calls[0][0]).toBe('run-A');
    expect(await screen.findByText('for run run-A')).toBeTruthy();

    fireEvent.change(input, { target: { value: 'run-B' } });
    expect(screen.queryByText('for run run-A')).toBeNull();

    fireEvent.change(input, { target: { value: 'run-A' } });
    expect(screen.getByText('for run run-A')).toBeTruthy();
  });

  it("hides the previous run's error once the field names another run", async () => {
    mock.mockRejectedValue(new Error('capsule not found'));
    render(<Panel runIds={[]} />);
    const input = screen.getByLabelText(runLabel);
    prepare?.();
    fireEvent.change(input, { target: { value: 'run-A' } });
    fireEvent.click(screen.getByRole('button', { name: button }));
    expect(await screen.findByText('capsule not found')).toBeTruthy();

    fireEvent.change(input, { target: { value: 'run-B' } });
    expect(screen.queryByText('capsule not found')).toBeNull();
  });
});

describe('NIS2Panel report label', () => {
  it('names the phase and incident it was made for, not the ones selected now', async () => {
    exportNis2.mockResolvedValue({ ok: true, missing_fields: 0 });
    render(<NIS2Panel runIds={[]} />);
    fireEvent.change(screen.getByLabelText('Incident ID'), { target: { value: 'INC-1' } });
    fireEvent.change(screen.getByLabelText('Capsule run ID'), { target: { value: 'run-A' } });
    fireEvent.click(screen.getByRole('button', { name: 'Export' }));
    expect(await screen.findByText(/Phase 1 report generated for incident INC-1/)).toBeTruthy();
    // Selecting phase 3 afterwards does not relabel the phase-1 report.
    fireEvent.click(screen.getByRole('button', { name: '3' }));
    expect(screen.getByText(/Phase 1 report generated for incident INC-1/)).toBeTruthy();
  });
});
