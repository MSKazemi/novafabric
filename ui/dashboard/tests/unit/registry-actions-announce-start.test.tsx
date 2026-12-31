/**
 * A confirmation, an approval, a suggested registration and a bulk promotion changed only
 * their button's label while they ran. A screen reader was told how each one ended (the
 * toast region) but not that it had started.
 */
import { render, screen, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import ConfirmDialog from '@/components/ui/ConfirmDialog';
import ApprovalsDialog from '@/components/dashboard/tabs/registry/ApprovalsDialog';
import SuggestionDraftDialog from '@/components/dashboard/tabs/registry/SuggestionDraftDialog';
import AssetList from '@/components/dashboard/tabs/registry/AssetList';
import type { AssetSummary, RegistrationSuggestion } from '@/lib/api';

const said = () => screen.queryAllByRole('status').map((n) => n.textContent).join('');

describe('a confirmation dialog', () => {
  const dialog = (pending: boolean) => (
    <ConfirmDialog title="Roll back asset" pending={pending} onConfirm={vi.fn()} onCancel={vi.fn()} />
  );

  it('says that the action started, inside the dialog', () => {
    const { rerender } = render(dialog(false));
    expect(within(screen.getByRole('dialog')).getByRole('status').textContent).toBe('');
    rerender(dialog(true));
    expect(within(screen.getByRole('dialog')).getByRole('status').textContent).toBe('Roll back asset: in progress.');
  });

  it('claims no result when the action ends: the toast or the error box says it', () => {
    const { rerender } = render(dialog(true));
    rerender(dialog(false));
    expect(said()).toBe('');
  });
});

describe('the registry actions outside a confirmation dialog', () => {
  const asset = { id: 'a1', name: 'triage-prompt', version: '1.0.0' } as AssetSummary;

  it('says that an approval is being recorded', () => {
    const dialog = (busy: boolean) => (
      <ApprovalsDialog
        asset={asset} approvals={[]} required={2} loading={false} role="reviewer" setRole={vi.fn()}
        note="" setNote={vi.fn()} busy={busy} onSubmit={vi.fn()} onClose={vi.fn()}
      />
    );
    const { rerender } = render(dialog(false));
    expect(said()).toBe('');
    rerender(dialog(true));
    expect(said()).toBe('Approval: in progress.');
  });

  it('says that a suggested asset is being registered', () => {
    const suggestion = {
      asset_type: 'prompt', detected_name: 'triage', draft_spec_yaml: 'name: triage', warnings: [],
    } as unknown as RegistrationSuggestion;
    const dialog = (busy: boolean) => (
      <SuggestionDraftDialog suggestion={suggestion} busy={busy} onRegister={vi.fn()} onClose={vi.fn()} />
    );
    const { rerender } = render(dialog(false));
    expect(said()).toBe('');
    rerender(dialog(true));
    expect(said()).toBe('Registration: in progress.');
  });

  it('says that a bulk promotion is running', () => {
    const list = (bulkBusy: boolean) => (
      <AssetList
        visibleAssets={[]} loadedCount={0} totalAssets={0} selectedIds={new Set(['a1'])}
        setSelectedIds={vi.fn()} sparklineHistory={{}} sparklineErrors={{}} onRetrySparkline={vi.fn()}
        rowRefCallback={vi.fn()} versionsByName={{}} onEval={vi.fn()} onPromote={vi.fn()}
        onCompareOpen={vi.fn()} onRollback={vi.fn()} onApprovalOpen={vi.fn()} onUnregister={vi.fn()}
        bulkBusy={bulkBusy} onBulkPromote={vi.fn()} hasMore={false} loadingMore={false} loadMore={vi.fn()}
      />
    );
    const { rerender } = render(list(false));
    expect(said()).toBe('');
    rerender(list(true));
    expect(said()).toBe('Bulk promotion: in progress.');
  });
});
