/**
 * A refused read in a tab reads as refused: it is not shown as an empty list, as "no data" or as
 * a figure.
 */
import { fireEvent, render, renderHook, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const mocks = vi.hoisted(() => ({
  costPricing: vi.fn(), costReport: vi.fn(), analyticsSummary: vi.fn(),
  lineageEmitOpenLineage: vi.fn(), getRunSafetyCase: vi.fn(), listEvidence: vi.fn(), getAsset: vi.fn(),
}));

vi.mock('@/lib/api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/api')>()),
  api: { ...mocks, listRuns: vi.fn(async () => ({ runs: [] })) },
}));

import AnalyticsTab from '@/components/dashboard/tabs/AnalyticsTab';
import CostTab from '@/components/dashboard/tabs/CostTab';
import EvidenceTab from '@/components/dashboard/tabs/EvidenceTab';
import { OpenLineageExportPanel } from '@/components/dashboard/tabs/LineageTab';
import SpineTab from '@/components/dashboard/tabs/SpineTab';
import ApprovalsDialog from '@/components/dashboard/tabs/registry/ApprovalsDialog';
import { useAssetDetail } from '@/components/dashboard/tabs/registry/useAssetDetail';
import { EvalDialog } from '@/components/dashboard/tabs/registry/LifecycleDialogs';
import RegistryBrowser from '@/components/registry/RegistryBrowser';
import ReplayabilityReport from '@/components/replay/ReplayabilityReport';
import ReplayProvenance from '@/components/replay/ReplayProvenance';
import type { AssetSummary, ReplayabilityView } from '@/lib/api';

const refused = () => Object.assign(new Error("scope 'read' required"), { status: 403 });
/** The sentence `readFailureText` makes of that refusal, as the hooks hold it. */
const REFUSAL = "Refused by the server (HTTP 403): scope 'read' required";
const asset = { id: 'a-1', name: 'model/x', version: '1.0.0' } as unknown as AssetSummary;

describe('a refused read in a tab', () => {
  beforeEach(() => {
    for (const m of Object.values(mocks)) m.mockReset().mockRejectedValue(refused());
  });

  it('Cost: the price table is refused, not "no pricing entries"', async () => {
    render(<CostTab />);
    expect(await screen.findByText('Refused: the price table')).toBeInTheDocument();
    expect(screen.getByText('Refused: the cost report')).toBeInTheDocument();
    expect(screen.queryByText('no pricing entries')).toBeNull();
  });

  it('Analytics: the summary is refused, not an empty window or zero runs', async () => {
    const { container } = render(<AnalyticsTab />);
    expect(await screen.findByText('Refused: the analytics summary')).toBeInTheDocument();
    expect(screen.getByRole('alert')).toHaveTextContent("scope 'read' required");
    expect(container).not.toHaveTextContent(/No runs in the selected window/);
    expect(screen.queryByText('0')).toBeNull();
  });

  it('Lineage: a refused OpenLineage export is refused, not a failed load', async () => {
    render(<OpenLineageExportPanel runIds={[]} />);
    fireEvent.change(screen.getByLabelText('Run ID'), { target: { value: 'R1' } });
    fireEvent.click(screen.getByRole('button', { name: 'Export events' }));
    expect(await screen.findByText('Refused: the OpenLineage events')).toBeInTheDocument();
  });

  it('Spine: a refused safety case is refused, not a failed load', async () => {
    render(<SpineTab />);
    fireEvent.change(screen.getByPlaceholderText('01JABC…'), { target: { value: 'R1' } });
    fireEvent.click(screen.getByRole('button', { name: 'Build safety-case' }));
    expect(await screen.findByText('Refused: the safety case')).toBeInTheDocument();
  });

  it('Evidence: the bundle list is refused, not a failed load or an empty list', async () => {
    render(<EvidenceTab />);
    expect(await screen.findByText('Refused: the evidence bundles')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Retry loading the evidence bundles' })).toBeInTheDocument();
  });

  it('Replay: the replayability report is refused', () => {
    render(<ReplayabilityReport view={null} loading={false} error={REFUSAL} onRetry={() => {}} />);
    expect(screen.getByText('Refused: the replayability report')).toBeInTheDocument();
    expect(screen.getByRole('alert')).toHaveTextContent(/Servability is unknown/);
  });

  it('Replay: a failed list of recorded replays leaves unknown whether any exist', () => {
    const view = { run_id: 'R1', recorded_replays: [], recorded_replays_error: 'disk error' } as unknown as ReplayabilityView;
    render(<ReplayProvenance view={view} loading={false} capsuleRef="/c/R1" runId="R1" onCompare={() => {}} />);
    expect(screen.getByText('Could not load the recorded replays')).toBeInTheDocument();
    expect(screen.getByRole('alert')).toHaveTextContent(/disk error.*Whether any exist is unknown/);
    expect(screen.queryByText(/No replay of this run has been recorded/)).toBeNull();
  });

  it('Registry: the detail of an asset is refused', () => {
    const record = { name: 'model/x', version: '1.0.0', type: 'model', status: 'development', description: '', tags: [], spec: {} };
    render(<RegistryBrowser
      assets={[record as never]} evalResults={[]}
      detailStatus={{ asset: 'model/x@1.0.0', state: 'error', error: REFUSAL }}
    />);
    expect(screen.getByText("Refused: this asset's spec and eval results")).toBeInTheDocument();
  });

  it('Registry: a refused asset detail reaches the browser as a refusal', async () => {
    const { result } = renderHook(() => useAssetDetail('a-1', 0));
    await waitFor(() => expect(result.current.error).toBe(REFUSAL));
  });

  it('Registry: the eval history of a dialog is refused, not "no eval runs"', () => {
    render(<EvalDialog
      target={asset} history={null} historyLoading={false} historyError={REFUSAL}
      busy={false} onConfirm={() => {}} onCancel={() => {}}
    />);
    expect(screen.getByText('Refused: the eval history')).toBeInTheDocument();
    expect(screen.queryByText(/No eval runs recorded yet/)).toBeNull();
  });

  it('Registry: the approvals of a dialog are refused, not "0 recorded"', () => {
    render(<ApprovalsDialog
      asset={asset} approvals={[]} required={2} loading={false} error={REFUSAL}
      role="reviewer" setRole={() => {}} note="" setNote={() => {}}
      busy={false} onSubmit={() => {}} onClose={() => {}}
    />);
    expect(screen.getByText('Refused: the approvals')).toBeInTheDocument();
    expect(screen.queryByText(/approvals? recorded/)).toBeNull();
  });
});
