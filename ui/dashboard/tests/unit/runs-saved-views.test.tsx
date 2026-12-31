/**
 * ADR-0232 D4 — the Runs saved-views bar writes `nova view`s when the server
 * offers them, and falls back to browser-local views when it does not.
 */
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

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

const current = {
  search: '', statusFilter: 'error' as const, sort: 'oldest' as const,
  since: '2026-09-01', until: '', filter: 'model:gpt-4o', scope: 'tree',
};

const serverView = (over: Record<string, unknown> = {}) => ({
  view_id: 'errs', name: 'errs', description: null, tags: ['dashboard:runs'],
  query: {}, created_at: '', updated_at: null, view_hash: 'sha256:x',
  dashboard: { f: 'status:error', scope: 'node', since: '', until: '', status: 'all', sort: 'newest' },
  dashboard_unavailable_reason: null, cli_equivalent: 'nova view run errs',
  ...over,
});

describe('RunsSavedViewsBar', () => {
  beforeEach(() => {
    localStorage.clear();
    listSavedViews.mockReset(); saveView.mockReset(); deleteView.mockReset();
  });

  it('saves the view state as a nova view and lists it back', async () => {
    listSavedViews.mockResolvedValueOnce({ views_dir: '/v', views: [], warnings: [] })
      .mockResolvedValueOnce({ views_dir: '/v', views: [serverView()], warnings: [] });
    saveView.mockResolvedValue({ ok: true, path: '/v/errs.yaml', view: serverView() });
    render(<RunsSavedViewsBar current={current} onApply={() => {}} />);
    await waitFor(() => expect(listSavedViews).toHaveBeenCalled());
    fireEvent.change(screen.getByLabelText('Saved view name'), { target: { value: 'errs' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(saveView).toHaveBeenCalledWith('errs', {
      f: 'model:gpt-4o', scope: 'tree', since: '2026-09-01', until: '', status: 'error', sort: 'oldest',
    }, false));
    expect(await screen.findByTestId('server-view')).toHaveTextContent('errs');
    expect(localStorage.getItem('nova.savedViews.runs')).toBeNull();
  });

  it('applies a server view and disables one the Runs view cannot express', async () => {
    listSavedViews.mockResolvedValue({
      views_dir: '/v', warnings: [],
      views: [serverView(), serverView({
        view_id: 'two', name: 'two', dashboard: null,
        dashboard_unavailable_reason: "predicate 'model IN (a, b)' has no filter-bar form",
      })],
    });
    const onApply = vi.fn();
    render(<RunsSavedViewsBar current={current} onApply={onApply} />);
    fireEvent.click(await screen.findByRole('button', { name: 'errs' }));
    expect(onApply).toHaveBeenCalledWith(expect.objectContaining({ filter: 'status:error', scope: 'node', search: '' }));
    const two = screen.getByRole('button', { name: 'two' });
    expect(two).toBeDisabled();
    expect(two).toHaveAttribute('title', expect.stringContaining('no filter-bar form'));
  });

  it('does not say "none saved", nor save in this browser, before the list has answered', () => {
    listSavedViews.mockReturnValue(new Promise(() => {}));
    render(<RunsSavedViewsBar current={current} onApply={() => {}} />);
    expect(screen.queryByText('none saved')).toBeNull();
    const name = screen.getByLabelText('Saved view name');
    fireEvent.change(name, { target: { value: 'mine' } });
    expect(screen.getByRole('button', { name: 'Save' })).toBeDisabled();
    fireEvent.keyDown(name, { key: 'Enter' });
    expect(localStorage.getItem('nova.savedViews.runs')).toBeNull();
  });

  it('says a cut list with no view is partial, not that none is saved', async () => {
    listSavedViews.mockResolvedValue({
      views_dir: '/v', views: [], truncated: true, warnings: ['only the first 1,000 view files are listed'],
    });
    render(<RunsSavedViewsBar current={current} onApply={() => {}} />);
    expect(await screen.findByTestId('saved-views-part')).toHaveTextContent('Partial: only the first 1,000 view files are listed.');
    expect(screen.queryByText('none saved')).toBeNull();
  });

  it('falls back to browser-local views when the server has none to offer', async () => {
    listSavedViews.mockRejectedValue(new Error('404 Not Found'));
    render(<RunsSavedViewsBar current={current} onApply={() => {}} />);
    expect(await screen.findByTestId('views-local-fallback')).toHaveTextContent('404 Not Found');
    fireEvent.change(screen.getByLabelText('Saved view name'), { target: { value: 'mine' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    expect(saveView).not.toHaveBeenCalled();
    expect(JSON.parse(localStorage.getItem('nova.savedViews.runs') ?? '[]')[0].name).toBe('mine');
    expect(screen.getByTestId('local-view')).toHaveTextContent('mine');
  });

  it('names the server\'s views folder in the commands it shows', async () => {
    listSavedViews.mockResolvedValue({ views_dir: '/srv/views', views: [serverView()], warnings: [] });
    render(<RunsSavedViewsBar current={current} onApply={() => {}} />);
    const apply = await screen.findByRole('button', { name: 'errs' });
    expect(apply.title).toContain('nova view run errs --views-dir /srv/views');
    expect(screen.getByRole('button', { name: 'Delete view errs' }).title).toContain('nova view rm errs --views-dir /srv/views');
    fireEvent.change(screen.getByLabelText('Saved view name'), { target: { value: 'slow' } });
    expect(screen.getByText(/^nova view save/).textContent).toContain('--views-dir /srv/views');
  });


  it('says which folder the gap stands for', async () => {
    listSavedViews.mockResolvedValue({ views_dir: 'views', views: [serverView()], warnings: [] });
    render(<RunsSavedViewsBar current={current} onApply={() => {}} />);
    fireEvent.click(await screen.findByRole('button', { name: 'Show view errs' }));
    fireEvent.change(screen.getByLabelText('Saved view name'), { target: { value: 'slow' } });
    expect(screen.getAllByText(/<views_dir> is the server's views folder/)).toHaveLength(2);
  });

});
