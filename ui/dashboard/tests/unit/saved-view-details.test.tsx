/**
 * The record of a saved view in the Runs saved views bar: what `nova view show <id>`
 * prints, from the list the bar already read. Showing it sends nothing, an absent value
 * is said as absent, and the reason a view cannot be applied can be read without a tooltip.
 */
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const listSavedViews = vi.fn();
const saveView = vi.fn();
const deleteView = vi.fn();

vi.mock('@/lib/api', () => ({
  api: {
    listSavedViews: (...a: unknown[]) => listSavedViews(...a),
    saveView: (...a: unknown[]) => saveView(...a),
    deleteView: (...a: unknown[]) => deleteView(...a),
  },
}));

import RunsSavedViewsBar from '@/components/dashboard/tabs/runs/RunsSavedViewsBar';
import { viewShowCommand } from '@/components/dashboard/tabs/runs/SavedViewDetails';

const current = {
  search: '', statusFilter: 'all' as const, sort: 'newest' as const, since: '', until: '', filter: '', scope: 'node',
};

const ERRS = {
  view_id: 'errs', name: 'Errors this week', description: 'Failed runs of the review agent', tags: ['dashboard:runs', 'triage'],
  query: { select: ['count()'], where: ['status:error'], since: '2026-12-18' },
  created_at: '2026-12-20T09:00:00Z', updated_at: '2026-12-22T10:30:00Z', view_hash: 'sha256:abc123',
  dashboard: { f: 'status:error', scope: 'node', since: '2026-12-18', until: '', status: 'all', sort: 'newest' },
  dashboard_unavailable_reason: null, cli_equivalent: 'nova view run errs',
};
const COST = {
  view_id: 'cost-by-model', name: 'cost-by-model', description: null, tags: [],
  query: { select: ['sum(cost)'], group_by: ['model'] },
  created_at: '2026-12-01T08:00:00Z', updated_at: null, view_hash: 'sha256:def456',
  dashboard: null, dashboard_unavailable_reason: 'the query groups by model, which the run list cannot show',
  cli_equivalent: 'nova view run cost-by-model',
};

beforeEach(() => {
  localStorage.clear();
  listSavedViews.mockReset(); saveView.mockReset(); deleteView.mockReset();
  listSavedViews.mockResolvedValue({ views_dir: '/v', views: [ERRS, COST], warnings: [] });
});
afterEach(cleanup);

async function bar() {
  render(<RunsSavedViewsBar current={current} onApply={() => {}} />);
  await screen.findByRole('button', { name: 'Show view Errors this week' });
}

describe('the record of a saved view', () => {
  it('is closed at first, and its control says so', async () => {
    await bar();
    const show = screen.getByRole('button', { name: 'Show view Errors this week' });
    expect(show.getAttribute('aria-expanded')).toBe('false');
    expect(screen.queryByRole('region', { name: /Saved view/ })).toBeNull();
  });

  it('shows what the list holds about the view, without a request', async () => {
    await bar();
    const calls = listSavedViews.mock.calls.length;
    const show = screen.getByRole('button', { name: 'Show view Errors this week' });
    fireEvent.click(show);
    expect(show.getAttribute('aria-expanded')).toBe('true');
    const record = screen.getByRole('region', { name: 'Saved view Errors this week' });
    expect(show.getAttribute('aria-controls')).toBe(record.id);
    const text = record.textContent ?? '';
    for (const part of [
      'errs', 'Errors this week', 'Failed runs of the review agent', 'dashboard:runs, triage',
      '2026-12-20 09:00:00 UTC', '2026-12-22 10:30:00 UTC', 'sha256:abc123',
      'Can be applied to the run list',
    ]) expect(text).toContain(part);
    const query = within(record).getByTestId('saved-view-query').textContent ?? '';
    expect(JSON.parse(query)).toEqual(ERRS.query);
    expect(listSavedViews.mock.calls.length).toBe(calls);
    expect(saveView).not.toHaveBeenCalled();
    expect(deleteView).not.toHaveBeenCalled();
  });

  it('says an absent value as absent, and gives the reason a view cannot be applied', async () => {
    await bar();
    fireEvent.click(screen.getByRole('button', { name: 'Show view cost-by-model' }));
    const text = screen.getByRole('region', { name: 'Saved view cost-by-model' }).textContent ?? '';
    expect(text).toContain('No description');
    expect(text).toContain('No tags');
    expect(text).toContain('Never updated');
    expect(text).toContain('Cannot be applied to the run list: the query groups by model, which the run list cannot show');
  });

  it('shows one record at a time, and closes on a second click', async () => {
    await bar();
    const first = screen.getByRole('button', { name: 'Show view Errors this week' });
    const second = screen.getByRole('button', { name: 'Show view cost-by-model' });
    fireEvent.click(first);
    fireEvent.click(second);
    expect(screen.queryByRole('region', { name: 'Saved view Errors this week' })).toBeNull();
    expect(screen.getByRole('region', { name: 'Saved view cost-by-model' })).toBeTruthy();
    expect(first.getAttribute('aria-expanded')).toBe('false');
    fireEvent.click(second);
    expect(screen.queryByRole('region', { name: /Saved view/ })).toBeNull();
    expect(second.getAttribute('aria-expanded')).toBe('false');
  });

  it('shows the command line of the same record, and what only the terminal prints', async () => {
    await bar();
    fireEvent.click(screen.getByRole('button', { name: 'Show view Errors this week' }));
    const record = screen.getByRole('region', { name: 'Saved view Errors this week' });
    expect(within(record).getByTestId('saved-view-command').textContent).toBe('nova view show errs --views-dir /v');
    expect(record.textContent).toContain('display settings');
    expect(record.textContent).not.toContain("is the server's views folder");
    expect(record.textContent).toContain('file');
  });

  it('builds the command line with the id quoted when it needs it', () => {
    expect(viewShowCommand('errs', '/srv/views')).toBe('nova view show errs --views-dir /srv/views');
    expect(viewShowCommand('my view', '~/nova/views')).toBe("nova view show 'my view' --views-dir ~/nova/views");
    expect(viewShowCommand('-x', '/v')).toBe('nova view show --views-dir /v -- -x');
  });

  it('leaves a gap for a views folder the server did not name whole', () => {
    // A bare name or a relative path does not say which folder it is.
    for (const dir of ['views', '.novafabric/views', '']) {
      expect(viewShowCommand('errs', dir)).toBe('nova view show errs --views-dir <views_dir>');
    }
  });

  it('closes the record of a view that was deleted', async () => {
    deleteView.mockResolvedValue({ ok: true });
    await bar();
    fireEvent.click(screen.getByRole('button', { name: 'Show view Errors this week' }));
    listSavedViews.mockResolvedValue({ views_dir: '/v', views: [COST], warnings: [] });
    fireEvent.click(screen.getByRole('button', { name: 'Delete view Errors this week' }));
    fireEvent.click(screen.getByRole('button', { name: 'Delete' }));
    await waitFor(() => expect(screen.queryByRole('button', { name: 'Show view Errors this week' })).toBeNull());
    expect(screen.queryByRole('region', { name: /Saved view/ })).toBeNull();
  });

  it('deletes a server view only after the question, and says that it did', async () => {
    deleteView.mockResolvedValue({ ok: true });
    await bar();
    const remove = screen.getByRole('button', { name: 'Delete view Errors this week' });
    fireEvent.click(remove);
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(deleteView).not.toHaveBeenCalled();

    fireEvent.click(remove);
    fireEvent.click(screen.getByRole('button', { name: 'Delete' }));
    expect(deleteView).toHaveBeenCalledWith('errs');
    await screen.findByText('Deleted view "Errors this week".');
  });

  it('offers no record for a view saved in this browser only', async () => {
    localStorage.setItem('nova.savedViews.runs', JSON.stringify([{ name: 'mine', value: current }]));
    await bar();
    // The local view is listed, with its delete button and no record control.
    expect(screen.getByRole('button', { name: 'Delete local view mine' })).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Show view mine' })).toBeNull();
  });
});

describe('a view whose id is withheld for this credential', () => {
  const WITHHELD = {
    ...ERRS, view_id: 'view-withheld-0123456789abcdef', name: '[MASKED:email]',
    cli_equivalent: '[REDACTED]',
  };

  beforeEach(() => {
    listSavedViews.mockResolvedValue({ views_dir: '/v', views: [WITHHELD], warnings: [] });
  });

  it('offers no command with the stand-in id, and says where the stored one is', async () => {
    render(<RunsSavedViewsBar current={current} onApply={() => {}} />);
    fireEvent.click(await screen.findByRole('button', { name: 'Show view [MASKED:email]' }));

    const record = screen.getByRole('region', { name: 'Saved view [MASKED:email]' });
    expect(within(record).queryByTestId('saved-view-command')).toBeNull();
    expect(within(record).queryByRole('button', { name: /Copy command/ })).toBeNull();
    expect(record.textContent).toContain('nova view list');
    for (const control of within(screen.getByTestId('server-view')).getAllByRole('button')) {
      expect(control.getAttribute('title')).not.toMatch(/nova view|view-withheld/);
    }
  });

  it('reads the list again when the server no longer knows the id', async () => {
    deleteView.mockRejectedValue(Object.assign(new Error('no saved view has this id'), { status: 404 }));
    render(<RunsSavedViewsBar current={current} onApply={() => {}} />);
    const remove = await screen.findByRole('button', { name: 'Delete view [MASKED:email]' });
    const calls = listSavedViews.mock.calls.length;

    fireEvent.click(remove);
    fireEvent.click(screen.getByRole('button', { name: 'Delete' }));

    await waitFor(() => expect(listSavedViews.mock.calls.length).toBe(calls + 1));
    expect(screen.getByRole('alert').textContent).toContain('no saved view has this id');
  });
});
