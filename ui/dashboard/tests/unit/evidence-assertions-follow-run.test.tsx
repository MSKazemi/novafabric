/**
 * Evidence tab, "Evidence assertions": a result belongs to the run it was asked for. It leaves
 * the screen when another run id is typed, and a late answer never appears under another id.
 */
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import EvidenceTab from '@/components/dashboard/tabs/EvidenceTab';
import { api } from '@/lib/api';

type Bind = Awaited<ReturnType<typeof api.evidenceBind>>;
type Completeness = Awaited<ReturnType<typeof api.evidenceCompleteness>>;

const bound = (run_id: string): Bind => ({ ok: true, run_id, profile: 'nist-ai-rmf', count: 7, bindings: [] });
const complete = (run_id: string): Completeness => ({ ok: true, run_id, assertion: { verdict: 'canary-complete' } });

const type = (value: string) => fireEvent.change(screen.getByRole('textbox', { name: 'Run ID' }), { target: { value } });
const click = (name: RegExp) => fireEvent.click(screen.getByRole('button', { name }));

beforeEach(() => {
  vi.spyOn(api, 'listEvidence').mockResolvedValue({ bundles: [], count: 0 });
});
afterEach(() => vi.restoreAllMocks());

describe.each([
  ['Bind', /^Bind/, /7 bindings against/, () => vi.spyOn(api, 'evidenceBind'), bound],
  ['Completeness', /^Completeness$/, /canary-complete/, () => vi.spyOn(api, 'evidenceCompleteness'), complete],
] as const)('%s', (_name, button, shown, spy, answer) => {
  it('names its run, and leaves when another run id is typed', async () => {
    (spy() as ReturnType<typeof vi.fn>).mockImplementation(async (id: string) => answer(id));
    render(<EvidenceTab />);
    await screen.findByRole('textbox', { name: 'Run ID' });
    type('RUN-A');
    click(button);
    expect(await screen.findByText(shown)).toBeInTheDocument();
    expect(screen.getByText('RUN-A')).toBeInTheDocument();

    type('RUN-B');
    expect(screen.queryByText(shown)).toBeNull();
    expect(screen.queryByText('RUN-A')).toBeNull();
  });

  it('never shows a late answer under another run id', async () => {
    let settle: (v: unknown) => void = () => {};
    const call = (spy() as ReturnType<typeof vi.fn>).mockImplementation(() => new Promise((r) => { settle = r; }));
    render(<EvidenceTab />);
    await screen.findByRole('textbox', { name: 'Run ID' });
    type('RUN-A');
    click(button);
    await waitFor(() => expect(call).toHaveBeenCalledWith('RUN-A'));
    type('RUN-B');
    await act(async () => { settle(answer('RUN-A')); });
    // The control: the answer did arrive, and the panel is idle again.
    await waitFor(() => expect(screen.getByRole('button', { name: button })).toBeEnabled());
    expect(screen.queryByText(shown)).toBeNull();
  });
});
