/**
 * Storage → Retention: what `nova retention status`, `plan` and `explain` print, asked of the
 * server (experimental). The section removes nothing and offers no control that does.
 */
import { cleanup, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { CapabilityState } from '@/lib/featureGate';

const served = vi.hoisted(() => ({ state: { state: 'available' } as unknown }));
const consoleRead = vi.hoisted(() => vi.fn());

vi.mock('@/lib/featureGate', async (orig) => ({
  ...(await orig<typeof import('@/lib/featureGate')>()),
  useCapabilityState: () => served.state as CapabilityState,
}));
vi.mock('@/lib/api', async (orig) => {
  const real = await orig<typeof import('@/lib/api')>();
  return { ...real, api: { ...real.api, consoleRead } };
});

import RetentionSection, { NOTHING_REMOVED } from '@/components/dashboard/tabs/storage/RetentionSection';
import { ServeApiError } from '@/lib/api';

const answer = (result: unknown, over: Record<string, unknown> = {}) => ({
  operation: 'retention', result, truncated: false, warnings: [], ...over,
});
const unknown = { unreadable_capsules: [], redaction_manifest_unreadable: [] };
const binding = (over: Record<string, unknown> = {}) => ({
  binding_id: 'logs-30d', action: 'purge', due_now: 2, held: 1, due_now_refused: 1,
  excluded_capture_capsules: 0, next_due_at: '2027-01-02T00:00:00+00:00', ...over,
});
const status = (bindings: unknown[] = [binding()]) => ({
  registry: 'prod', include_capture_capsules: false, capture_capsules_enumerated: 3, bindings, unknown_subjects: unknown,
});
const record = (item: string, over: Record<string, unknown> = {}) => ({
  item_id: item, binding_id: 'logs-30d', action: 'purge', outcome: 'dry-run', due_at: '2026-12-01T00:00:00+00:00', ...over,
});
const plan = (due: unknown[], held: unknown[] = [], over: Record<string, unknown> = {}) => ({
  mode: 'dry-run', registry: 'prod', due, held,
  capture_capsules: { included: false, enumerated: 3, excluded: [], notice: null }, unknown_subjects: unknown, ...over,
});
const serveBoth = (s: unknown, p: unknown, over: Record<string, unknown> = {}) => {
  consoleRead.mockImplementation(async (slug: string) => answer(slug === 'retention-status' ? s : p, over));
};

/** The live region of the preview: always mounted, empty until there is a result. */
const verdict = () => screen.getByTestId('retention-verdict').textContent;
const registry = () => screen.getByLabelText('Registry');
const previewButton = () => screen.getByRole('button', { name: /Preview retention/ }) as HTMLButtonElement;
const preview = async () => {
  await userEvent.type(registry(), 'prod');
  await userEvent.click(previewButton());
};

beforeEach(() => {
  served.state = { state: 'available' };
  consoleRead.mockReset();
});
afterEach(cleanup);

describe('retention preview', () => {
  it('says that nothing is removed, and reads nothing before a registry is named', () => {
    render(<RetentionSection />);
    expect(screen.getByText(NOTHING_REMOVED)).toBeTruthy();
    expect(previewButton().disabled).toBe(true);
    expect(consoleRead).not.toHaveBeenCalled();
    expect(screen.getByText('nova retention plan --registry <registry>')).toBeTruthy();
  });

  it('runs from the keyboard: the bindings first, then the plan, and no control that applies', async () => {
    serveBoth(status(), plan([record('run-a')], [record('run-b', { outcome: 'skipped', reason: 'legal_hold_active' })]));
    render(<RetentionSection />);
    await userEvent.type(registry(), 'prod{Enter}');
    await waitFor(() => expect(verdict()).toContain('Apply would act on 1 capsule · 1 held back'));
    expect(consoleRead.mock.calls.map((c) => c.slice(0, 2))).toEqual([
      ['retention-status', { registry: 'prod' }],
      ['retention-plan', { registry: 'prod' }],
    ]);
    const bindings = screen.getByRole('table', { name: 'Retention bindings' });
    expect(bindings.textContent).toContain('logs-30d');
    expect(bindings.textContent).toContain('2027-01-02T00:00:00+00:00');
    const rows = screen.getByRole('table', { name: 'Plan (dry run)' });
    expect(within(rows).getByRole('row', { name: /run-a/ }).textContent).toContain('would act');
    expect(within(rows).getByRole('row', { name: /run-b/ }).textContent).toContain('legal_hold_active');
    for (const control of screen.getAllByRole('button')) expect(control.textContent).not.toMatch(/apply/i);
    expect(screen.getByText('nova retention apply --registry prod')).toBeTruthy();
  });

  it('says when a registry has no enabled binding', async () => {
    serveBoth(status([]), plan([]));
    render(<RetentionSection />);
    await preview();
    await waitFor(() => expect(verdict()).toContain('Apply would act on no capsule'));
    expect(screen.getByText('This registry has no enabled retention binding.')).toBeTruthy();
  });

  it('gives a cut list no total, and shows the warnings and the capsules it could not read', async () => {
    const lost = { unreadable_capsules: ['run-broken'], redaction_manifest_unreadable: [], unreadable_keys: 2 };
    serveBoth({ ...status(), unknown_subjects: lost }, plan([record('run-a')], [], { unknown_subjects: lost }), {
      truncated: true, warnings: ['a legal-hold ledger could not be read completely; it counts as an active hold'],
    });
    render(<RetentionSection />);
    await preview();
    await waitFor(() => expect(verdict()).toContain('at least 1 capsule'));
    expect(screen.getByRole('table', { name: 'Retention bindings' }).parentElement!.textContent).toContain('(at least 1)');
    expect(screen.getByTestId('retention-unknown').textContent).toContain('at least 1 capsule');
    expect(screen.getByText(/counts as an active hold/)).toBeTruthy();
    expect(screen.getAllByText(/counts as an active hold/)).toHaveLength(1);
    expect(screen.getByTestId('retention-unknown').textContent).toContain('run-broken');
    expect(screen.getByTestId('retention-unknown').textContent).toContain('2 keys');
  });

  it('does not read a list the server cut to nothing as "none"', async () => {
    serveBoth(status([]), plan([]), { truncated: true });
    render(<RetentionSection />);
    await preview();
    await waitFor(() => expect(verdict()).toContain('The server cut the list, so capsules are not counted here'));
    expect(verdict()).not.toContain('no capsule');
    expect(screen.queryByText('This registry has no enabled retention binding.')).toBeNull();
  });

  it('has its live region before there is anything to announce', () => {
    render(<RetentionSection />);
    expect(screen.getByTestId('retention-verdict').getAttribute('role')).toBe('status');
    expect(verdict()).toBe('');
  });

  it('never says "no capsule" when not everything could be read', async () => {
    const lost = { unreadable_capsules: ['run-broken'], redaction_manifest_unreadable: [] };
    serveBoth({ ...status(), unknown_subjects: lost }, plan([], [], { unknown_subjects: lost }));
    render(<RetentionSection />);
    await preview();
    await waitFor(() => expect(verdict()).toContain('No capsule is shown as due, but not everything could be read'));
  });

  it('counts as a lower bound when a capsule could not be read', async () => {
    const lost = { unreadable_capsules: ['run-broken'], redaction_manifest_unreadable: [] };
    serveBoth(status(), plan([record('run-a')], [], { unknown_subjects: lost }));
    render(<RetentionSection />);
    await preview();
    await waitFor(() => expect(verdict()).toContain('Apply would act on at least 1 capsule'));
  });

  it('prints the whole notice about capture runs, with the setting to add', async () => {
    const notice = `${'3 capture capsules are not swept. '.repeat(8)}To include them set include_capture_capsules: true.`;
    serveBoth(status(), plan([], [], { capture_capsules: { included: false, enumerated: 3, excluded: [], notice } }));
    render(<RetentionSection />);
    await preview();
    await waitFor(() => expect(screen.getByText(/include_capture_capsules: true\./)).toBeTruthy());
  });

  it('prints a long reason whole', async () => {
    const reason = `worm_hold: ${'the storage lock of this capsule is still set; '.repeat(5)}wait, then retry`;
    serveBoth(status(), plan([], [record('run-b', { outcome: 'skipped', reason })]));
    render(<RetentionSection />);
    await preview();
    await waitFor(() => expect(screen.getByRole('table', { name: 'Plan (dry run)' }).textContent).toContain('wait, then retry'));
  });

  it('keeps "at least" on the total under a long cut table', async () => {
    const due = Array.from({ length: 201 }, (_, i) => record(`run-${i}`));
    serveBoth(status(), plan(due), { truncated: true });
    render(<RetentionSection />);
    await preview();
    await waitFor(() => expect(screen.getByText(/Showing the first 200 of at least 201\./)).toBeTruthy());
  });

  it('says which stores a purge would not clear', async () => {
    serveBoth(status(), plan([record('run-a')], [], { not_erased: ['object-store'] }));
    render(<RetentionSection />);
    await preview();
    await waitFor(() => expect(screen.getByRole('list', { name: 'Warnings of the server' }).textContent)
      .toContain('object-store would keep its copy'));
  });

  it('shows a refused read as that, and does not go on to the plan', async () => {
    consoleRead.mockRejectedValue(new ServeApiError(422, 'invalid registry name'));
    render(<RetentionSection />);
    await preview();
    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toContain('The server refused a value.');
    expect(alert.textContent).toContain('invalid registry name');
    expect(consoleRead).toHaveBeenCalledTimes(1);
    expect(verdict()).toBe('');
  });

  it('shows no count for an answer it cannot read', async () => {
    serveBoth(status(), { due: 'none' });
    render(<RetentionSection />);
    await preview();
    expect((await screen.findByRole('alert')).textContent).toContain('cannot be read');
    expect(verdict()).toBe('');
  });

  it('drops an earlier preview when the registry is edited', async () => {
    serveBoth(status(), plan([record('run-a')]));
    render(<RetentionSection />);
    await preview();
    await waitFor(() => expect(verdict()).not.toBe(''));
    await userEvent.type(registry(), '2');
    expect(verdict()).toBe('');
  });
});

describe('explain one capsule', () => {
  const explained = {
    registry: 'prod', item_id: 'run-a', created_at: '2026-10-01T00:00:00+00:00', manifest: 'capsule.yaml',
    swept_by_apply: false, expired: false, active_legal_holds: ['case-7'], worm_locked_until: '2028-01-01T00:00:00+00:00',
    binding_holds: [], binding_holds_unknown: [],
    matched_bindings: [{ binding_id: 'logs-30d', action: 'purge', due_at: '2026-10-31T00:00:00+00:00', due_now: true }],
  };

  it('shows the holds, the lock, whether apply acts on it and the matching bindings', async () => {
    consoleRead.mockResolvedValue(answer(explained, { warnings: ['the legal_hold of a retention binding holds this capsule'] }));
    render(<RetentionSection />);
    await userEvent.type(registry(), 'prod');
    await userEvent.type(screen.getByLabelText('Capsule id'), 'run-a{Enter}');
    const facts = await screen.findByTestId('retention-explanation');
    expect(consoleRead.mock.calls[0].slice(0, 2)).toEqual(['retention-explain', { registry: 'prod', capsule_id: 'run-a' }]);
    expect(facts.textContent).toContain('Matched by 1 binding, 1 due now');
    // A binding's own hold is not in this list, so it is named as the registry's.
    expect(facts.textContent).toContain('Active registry legal holds: case-7');
    expect(facts.textContent).toContain('2028-01-01T00:00:00+00:00');
    expect(facts.textContent).toContain('Apply does not act on this capsule');
    expect(facts.textContent).toContain('the legal_hold of a retention binding holds this capsule');
    expect(within(facts).getByRole('table', { name: 'Bindings that match' }).textContent).toContain('logs-30d');
  });
});

describe('what keeps a capsule', () => {
  const free = {
    registry: 'prod', item_id: 'run-a', created_at: '2026-10-01T00:00:00+00:00', swept_by_apply: true,
    active_legal_holds: [] as string[], worm_locked_until: null as string | null, binding_holds: [] as unknown[],
    binding_holds_unknown: [] as unknown[], matched_bindings: [] as unknown[],
  };
  const facts = async (over: Partial<typeof free>) => {
    consoleRead.mockResolvedValue(answer({ ...free, ...over }));
    render(<RetentionSection />);
    await userEvent.type(registry(), 'prod');
    await userEvent.type(screen.getByLabelText('Capsule id'), 'run-a{Enter}');
    return (await screen.findByTestId('retention-explanation')).textContent!;
  };
  const includes = 'Apply includes this capsule in its sweep';

  it('says that apply includes it only when nothing is listed against it', async () => {
    const text = await facts({});
    expect(text).toContain(includes);
    expect(text).toContain('Active registry legal holds: none listed');
    expect(text).toContain('Binding legal holds: none listed');
  });

  it('does not say it of a capsule under a registry hold', async () => {
    const text = await facts({ active_legal_holds: ['case-7'] });
    expect(text).not.toContain(includes);
    expect(text).toContain('A legal hold covers this capsule');
  });

  it('does not say it of a locked capsule', async () => {
    const text = await facts({ worm_locked_until: '2028-01-01T00:00:00+00:00' });
    expect(text).not.toContain(includes);
    expect(text).toContain('A storage lock keeps this capsule until 2028-01-01T00:00:00+00:00');
  });

  it('names the binding that holds it', async () => {
    const text = await facts({ binding_holds: [{ hold_id: 'binding:other/keep-7y', registry: 'other', binding_id: 'keep-7y' }] });
    expect(text).not.toContain(includes);
    expect(text).toContain('Binding legal holds: other/keep-7y');
    expect(text).toContain('A legal hold covers this capsule');
  });

  it('says unknown, never none, when the binding holds cannot be read', async () => {
    const text = await facts({ binding_holds_unknown: [{ registry: 'prod', binding_id: null, reason: 'the retention policy cannot be read' }] });
    expect(text).not.toContain(includes);
    expect(text).toContain('Binding legal holds: unknown (prod: the retention policy cannot be read)');
    expect(text).not.toContain('Binding legal holds: none');
  });

  it('names no registry for a location that cannot be read', async () => {
    const text = await facts({ binding_holds_unknown: [{ registry: '*', binding_id: null, reason: 'the retention policy cannot be read' }] });
    expect(text).toContain('unknown (a hold location: the retention policy cannot be read)');
  });

  it('shows nothing for an answer without the binding holds', async () => {
    const { binding_holds: _a, binding_holds_unknown: _b, ...older } = free;
    consoleRead.mockResolvedValue(answer(older));
    render(<RetentionSection />);
    await userEvent.type(registry(), 'prod');
    await userEvent.type(screen.getByLabelText('Capsule id'), 'run-a{Enter}');
    expect((await screen.findByRole('alert')).textContent).toContain('cannot be read');
    expect(screen.queryByTestId('retention-explanation')).toBeNull();
  });
});

describe('explain with a cut list of bindings', () => {
  const cut = (matched: unknown[]) => answer({
    registry: 'prod', item_id: 'run-a', created_at: '2026-10-01T00:00:00+00:00', swept_by_apply: true,
    active_legal_holds: [], worm_locked_until: null, matched_bindings: matched,
    binding_holds: [], binding_holds_unknown: [],
  }, { truncated: true });
  const explain = async () => {
    render(<RetentionSection />);
    await userEvent.type(registry(), 'prod');
    await userEvent.type(screen.getByLabelText('Capsule id'), 'run-a{Enter}');
    return screen.findByTestId('retention-explanation');
  };

  it('never says that no binding matches', async () => {
    consoleRead.mockResolvedValue(cut([]));
    const facts = await explain();
    expect(facts.textContent).toContain('The server cut the list of matching bindings');
    expect(facts.textContent).not.toContain('No enabled binding matches');
  });

  it('counts the ones it has as a lower bound', async () => {
    consoleRead.mockResolvedValue(cut([{ binding_id: 'logs-30d', action: 'purge', due_at: '2026-10-31T00:00:00+00:00', due_now: true }]));
    const facts = await explain();
    expect(facts.textContent).toContain('Matched by at least 1 binding, at least 1 due now');
    expect(facts.textContent).toContain('(at least 1)');
  });
});

describe('a server without the retention reads', () => {
  it('offers no form, says how to get it and keeps the command', () => {
    served.state = { state: 'not-enabled' };
    render(<RetentionSection />);
    expect(screen.queryByRole('button', { name: /Preview retention/ })).toBeNull();
    expect(screen.getByTestId('feature-unavailable').textContent).toContain('nova serve --experimental --console-read');
    expect(screen.getByTestId('feature-unavailable').textContent).toContain('nova retention plan');
    expect(screen.getByText(NOTHING_REMOVED)).toBeTruthy();
  });

  it('shows nothing to press while the server has not answered', () => {
    served.state = { state: 'pending' };
    render(<RetentionSection />);
    expect(screen.queryByRole('button', { name: /Preview retention/ })).toBeNull();
    expect(screen.queryByTestId('feature-unavailable')).toBeNull();
  });
});

describe('the states are drawn by the shared components', () => {
  const explainOne = async () => {
    await userEvent.type(registry(), 'prod');
    await userEvent.type(screen.getByLabelText('Capsule id'), 'run-a{Enter}');
  };

  it.each([
    ['the preview', preview],
    ['the explanation', explainOne],
  ])('loading: %s', async (_name, ask) => {
    consoleRead.mockReturnValue(new Promise(() => {}));
    render(<RetentionSection />);
    await ask();
    expect(screen.getByRole('status', { name: 'Loading' })).toBeTruthy();
  });

  it('the server has not answered yet', () => {
    served.state = { state: 'pending' };
    render(<RetentionSection />);
    expect(screen.getByTestId('capability-pending')).toBeTruthy();
  });

  it('keeps no control when the server has not said what it serves', () => {
    served.state = { state: 'unknown' };
    render(<RetentionSection />);
    expect(screen.queryByRole('button', { name: /Preview retention/ })).toBeNull();
    expect(screen.getByTestId('feature-unavailable').textContent).toContain('has not said what it serves');
  });

  it.each([
    ['the retention preview', preview],
    ['the retention explanation', explainOne],
  ])('denied, with a retry: %s', async (what, ask) => {
    consoleRead.mockRejectedValue(new ServeApiError(403, 'needs scope read'));
    render(<RetentionSection />);
    await ask();
    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toContain(`Refused: ${what}`);
    expect(alert.textContent).toContain('needs scope read');
    await userEvent.click(screen.getByRole('button', { name: `Retry loading ${what}` }));
    await waitFor(() => expect(consoleRead).toHaveBeenCalledTimes(2));
  });

  it.each([
    [500, 'Could not load the retention preview'],
    [405, 'Not available on this server: the retention preview'],
  ])('a %i is said as that', async (code, headline) => {
    consoleRead.mockRejectedValue(new ServeApiError(code, 'no'));
    render(<RetentionSection />);
    await preview();
    expect((await screen.findByRole('alert')).textContent).toContain(headline);
    expect(verdict()).toBe('');
  });

  it('an answer it cannot read is a failed read, with a retry', async () => {
    serveBoth(status(), { due: 'none' });
    render(<RetentionSection />);
    await preview();
    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toContain('Could not load the retention preview');
    expect(alert.textContent).toContain('cannot be read');
    expect(screen.getByRole('button', { name: 'Retry loading the retention preview' })).toBeTruthy();
  });

  it('partial: a cut preview', async () => {
    serveBoth(status(), plan([record('run-a')]), { truncated: true });
    render(<RetentionSection />);
    await preview();
    expect((await screen.findByTestId('retention-part')).textContent).toContain('The server cut this list.');
  });

  it('partial: a cut explanation', async () => {
    consoleRead.mockResolvedValue(answer({
      registry: 'prod', item_id: 'run-a', swept_by_apply: true, active_legal_holds: [], worm_locked_until: null,
      matched_bindings: [], binding_holds: [], binding_holds_unknown: [],
    }, { truncated: true }));
    render(<RetentionSection />);
    await explainOne();
    expect((await screen.findByTestId('retention-explain-part')).textContent).toContain('The server cut this list.');
  });

  it('partial: capsules that could not be read', async () => {
    const lost = { unreadable_capsules: ['run-broken'], redaction_manifest_unreadable: [] };
    serveBoth(status(), plan([], [], { unknown_subjects: lost }));
    render(<RetentionSection />);
    await preview();
    const part = await screen.findByTestId('retention-unknown');
    expect(part.querySelector('strong')?.textContent).toBe('Not everything could be read.');
  });
});
