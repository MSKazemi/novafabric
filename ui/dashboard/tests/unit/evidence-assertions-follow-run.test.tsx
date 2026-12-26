/**
 * Evidence tab, "Evidence of a run": completeness and control bindings belong to the run they were
 * asked for. They leave the screen when another run id is typed, and a late answer never appears
 * under another id.
 */
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import EvidenceTab from '@/components/dashboard/tabs/EvidenceTab';
import { api } from '@/lib/api';

type Bind = Awaited<ReturnType<typeof api.evidenceBind>>;
type Completeness = Awaited<ReturnType<typeof api.evidenceCompleteness>>;

const bound = (run_id: string): Bind => ({ ok: true, run_id, profile: 'nist-ai-rmf', count: 7, bindings: [] });
const complete = (run_id: string): Completeness => ({ ok: true, run_id, assertion: { capture_level: 'canary-level' } });

const type = (value: string) => fireEvent.change(screen.getByRole('textbox', { name: 'Run ID' }), { target: { value } });
const click = (name: RegExp | string) => fireEvent.click(screen.getByRole('button', { name }));
const row = (name: RegExp) => fireEvent.click(within(screen.getByRole('list', { name: 'Checks' })).getByRole('button', { name }));

beforeEach(() => {
  window.history.replaceState({}, '', '/dashboard?tab=evidence');
  vi.spyOn(api, 'listEvidence').mockResolvedValue({ bundles: [], count: 0 });
  vi.spyOn(api, 'capsuleVerify').mockResolvedValue({ sealed: false, configured: false });
  vi.spyOn(api, 'evidenceCompleteness').mockImplementation(async (id) => complete(id));
});
afterEach(() => vi.restoreAllMocks());

describe.each([
  ['Bind', /Control bindings/, /^Bind/, /7 bindings against/, () => vi.spyOn(api, 'evidenceBind'), bound],
  ['Completeness', /Completeness/, null, /canary-level/, () => vi.spyOn(api, 'evidenceCompleteness'), complete],
] as const)('%s', (_name, check, button, shown, spy, answer) => {
  const ask = () => {
    click('Check this run');
    row(check);
    if (button) click(button);
  };

  it('names its run, and leaves when another run id is typed', async () => {
    (spy() as ReturnType<typeof vi.fn>).mockImplementation(async (id: string) => answer(id));
    render(<EvidenceTab />);
    await screen.findByRole('textbox', { name: 'Run ID' });
    type('RUN-A');
    ask();
    expect((await screen.findAllByText(shown)).length).toBeGreaterThan(0);
    expect(screen.getByTestId('run-evidence-result')).toHaveTextContent('RUN-A');

    type('RUN-B');
    expect(screen.queryByText(shown)).toBeNull();
    expect(screen.getByTestId('run-evidence-result')).not.toHaveTextContent('RUN-A');
  });

  it('never shows a late answer under another run id', async () => {
    let settle: (v: unknown) => void = () => {};
    const call = (spy() as ReturnType<typeof vi.fn>).mockImplementation(() => new Promise((r) => { settle = r; }));
    render(<EvidenceTab />);
    await screen.findByRole('textbox', { name: 'Run ID' });
    type('RUN-A');
    ask();
    await waitFor(() => expect(call).toHaveBeenCalledWith('RUN-A'));
    type('RUN-B');
    await act(async () => { settle(answer('RUN-A')); });
    expect(screen.queryByText(shown)).toBeNull();
  });
});
