/** A refused, failed or partly failed action never reads as a success or as "nothing there". */
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const api = vi.hoisted(() => ({
  evalSuites: vi.fn(),
  evalCompare: vi.fn(),
  topologySeed: vi.fn(),
  reindexRuns: vi.fn(),
  kgIngestAll: vi.fn(),
  mcpScan: vi.fn(),
  registerFromSuggestion: vi.fn(),
  searchRuns: vi.fn(),
  listAssets: vi.fn(),
  incidentList: vi.fn(),
}));

vi.mock('@/lib/api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/api')>()),
  api,
}));

vi.mock('@/lib/featureGate', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/featureGate')>()),
  useCapabilityState: () => ({ state: 'available' }),
  useActionAvailability: () => ({ enabled: true }),
  isUnavailable: () => false,
}));

import { createPaletteSearch } from '@/components/dashboard/commands/paletteSearch';
import EvalTab from '@/components/dashboard/tabs/EvalTab';
import MaintenanceCard from '@/components/dashboard/tabs/infra/MaintenanceCard';
import MCPScanPanel from '@/components/dashboard/tabs/infra/MCPScanPanel';
import KGIngestAllPanel from '@/components/dashboard/tabs/kg/KGIngestAllPanel';
import { SuggestRegisterPanel } from '@/components/dashboard/tabs/registry/SuggestionsPanels';
import CommandPalette from '@/components/ui/CommandPalette';
import { ToastProvider } from '@/lib/ToastContext';

const click = (name: string | RegExp) => fireEvent.click(screen.getByRole('button', { name }));
const type = (el: HTMLElement, value: string) => fireEvent.change(el, { target: { value } });

beforeEach(() => {
  vi.resetAllMocks();
  api.evalSuites.mockResolvedValue({ suites: [] });
});

describe('eval compare', () => {
  const compare = async (body: Record<string, unknown>) => {
    api.evalCompare.mockResolvedValue(body);
    render(<ToastProvider><EvalTab /></ToastProvider>);
    type(screen.getByLabelText('Baseline results JSON'), '{}');
    type(screen.getByLabelText('Candidate results JSON'), '{}');
    click('Compare');
    await waitFor(() => expect(api.evalCompare).toHaveBeenCalled());
  };

  it('shows an invalid-input reply as a failure', async () => {
    const summary = 'baseline_json or candidate_json is not a valid EvalResult';
    await compare({ ok: false, regression_detected: false, summary, metrics: [] });
    await waitFor(() => expect(screen.getAllByText(summary).length).toBeGreaterThan(1));
    expect(screen.queryByText('Success:')).toBeNull();
    for (const el of screen.getAllByText(summary)) {
      expect(el.className).not.toContain('status-success');
    }
  });

  it('does not toast "Cannot compare" as a success', async () => {
    await compare({ ok: true, comparable: false, regression_detected: false, metrics: [] });
    expect((await screen.findAllByText('Cannot compare')).length).toBeGreaterThan(1);
    expect(screen.getByText('Error:')).toBeInTheDocument();
    expect(screen.queryByText('Success:')).toBeNull();
  });

  it('toasts a comparison without a regression as a success', async () => {
    await compare({ ok: true, comparable: true, regression_detected: false, metrics: [] });
    expect(await screen.findByText('Success:')).toBeInTheDocument();
  });
});

describe('maintenance', () => {
  const run = async (button: string, confirm: string) => {
    render(<ToastProvider><MaintenanceCard /></ToastProvider>);
    click(button);
    click(confirm);
  };

  it('reports a topology seed with errors as a failure', async () => {
    api.topologySeed.mockResolvedValue({ agents_added: 0, edges_added: 0, errors: ['cap-1: unreadable'] });
    await run('Re-seed topology', 'Re-seed');
    expect(await screen.findByText('Error:')).toBeInTheDocument();
    expect(screen.queryByText('Success:')).toBeNull();
  });

  it('reports a graph rebuild with failed capsules as a failure', async () => {
    api.kgIngestAll.mockResolvedValue({ ok: true, total: 3, failed: 1 });
    await run('Rebuild knowledge graph', 'Rebuild');
    expect(await screen.findByText('KG rebuild: 1 of 3 capsule(s) failed')).toBeInTheDocument();
    expect(screen.queryByText('Success:')).toBeNull();
  });
});

describe('knowledge graph re-ingest', () => {
  it.each([[0, '✓'], [2, '✗']] as const)('with %i failed capsules is marked %s', async (failed, mark) => {
    api.kgIngestAll.mockResolvedValue({ ok: true, total: 5, newly_ingested: 1, skipped: 2, failed });
    render(<KGIngestAllPanel onDone={() => {}} />);
    click('Re-ingest All');
    const line = await screen.findByText(/capsule\(s\) scanned/);
    expect(line.textContent).toContain(mark);
    expect(line.className).toContain(failed ? 'status-failure' : 'status-success');
  });
});

describe('knowledge graph re-ingest of an empty store', () => {
  it('is not marked as done', async () => {
    api.kgIngestAll.mockResolvedValue({ ok: true, total: 0, newly_ingested: 0, skipped: 0, failed: 0 });
    render(<KGIngestAllPanel onDone={() => {}} />);
    click('Re-ingest All');
    const line = await screen.findByText(/No capsule found/);
    expect(line.className).not.toContain('status-success');
    expect(screen.queryByText(/capsule\(s\) scanned/)).toBeNull();
  });
});

describe('MCP scan', () => {
  it('shows a failed scan as an error, not a report', async () => {
    api.mcpScan.mockResolvedValue({ ok: false, error: 'the manifest could not be scanned' });
    render(<MCPScanPanel />);
    click('Scan Manifest');
    expect(await screen.findByText('the manifest could not be scanned')).toBeInTheDocument();
    expect(screen.queryByText(/No risks detected/)).toBeNull();
  });
});

describe('suggested registration', () => {
  const suggestion = { asset_type: 'agent', detected_name: 'bot', draft_spec_yaml: 'name: bot' };

  const register = async () => {
    const onRefresh = vi.fn();
    const props = { suggestions: [suggestion], error: null, onRefresh };
    render(<SuggestRegisterPanel {...(props as unknown as Parameters<typeof SuggestRegisterPanel>[0])} />);
    click(/^register/i);
    await waitFor(() => expect(api.registerFromSuggestion).toHaveBeenCalled());
    return onRefresh;
  };

  it('reports a refusal with its reason', async () => {
    api.registerFromSuggestion.mockResolvedValue({ ok: false, error: 'already registered' });
    const onRefresh = await register();
    expect(await screen.findByText('✗ failed to register bot: already registered')).toBeInTheDocument();
    expect(onRefresh).not.toHaveBeenCalled();
  });

  it('reports a registration', async () => {
    api.registerFromSuggestion.mockResolvedValue({ ok: true, name: 'bot' });
    await register();
    expect(await screen.findByText('✓ registered bot')).toBeInTheDocument();
  });
});

describe('palette search', () => {
  const search = () => createPaletteSearch(() => {}, () => {});

  beforeEach(() => {
    api.searchRuns.mockResolvedValue({ items: [] });
    api.listAssets.mockResolvedValue({ assets: [] });
    api.incidentList.mockResolvedValue({ ok: true, incidents: [] });
  });

  it('keeps what was found when one read fails, and still rejects', async () => {
    api.searchRuns.mockResolvedValue({ items: [{ run_id: 'r1', status: 'success' }] });
    api.incidentList.mockResolvedValue({ ok: false, incidents: [], error: 'store unreadable' });
    await expect(search()('r1')).rejects.toMatchObject({ partial: [{ label: 'Run r1' }] });
  });

  it('says the search failed instead of "No matches."', async () => {
    api.listAssets.mockRejectedValue(new Error('503'));
    render(<CommandPalette commands={[]} onClose={() => {}} search={search()} />);
    type(screen.getByRole('combobox'), 'zz');
    await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('Search failed'));
    expect(screen.queryByText('No matches.')).toBeNull();
  });

  it('says "No matches." when every read answered', async () => {
    render(<CommandPalette commands={[]} onClose={() => {}} search={search()} />);
    type(screen.getByRole('combobox'), 'zz');
    await waitFor(() => expect(api.listAssets).toHaveBeenCalled());
    await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('No matches.'));
  });
});
