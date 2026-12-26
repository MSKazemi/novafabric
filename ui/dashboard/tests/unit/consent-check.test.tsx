/**
 * Records of a run → Conversation → consent receipts: the check `nova consent verify` runs,
 * asked of the server (experimental). The page computes nothing itself, and it never says
 * "intact" for an answer it cannot read.
 */
import { cleanup, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { CapabilityState } from '@/lib/featureGate';

const served = vi.hoisted(() => ({ state: { state: 'available' } as unknown, asked: [] as string[] }));
const consoleRead = vi.hoisted(() => vi.fn());

vi.mock('@/lib/featureGate', async (orig) => ({
  ...(await orig<typeof import('@/lib/featureGate')>()),
  useCapabilityState: (name: string) => {
    served.asked.push(name);
    return served.state as CapabilityState;
  },
}));
vi.mock('@/lib/api', async (orig) => {
  const real = await orig<typeof import('@/lib/api')>();
  return { ...real, api: { ...real.api, consoleRead } };
});

import ConsentCheck, { INTACT_MEANS } from '@/components/evidence/ConsentCheck';
import ConversationSection from '@/components/evidence/ConversationSection';
import { readConversation } from '@/lib/conversationRecords';
import { ServeApiError } from '@/lib/api';

const verdict = (over: Record<string, unknown> = {}) => ({
  index: 0, consent_id: 'consent-0001', digest_matches: true, turn_resolves: null, duplicate_id: false,
  withdrawn: false, ...over,
});
const answer = (result: unknown, over: Record<string, unknown> = {}) => ({
  operation: 'consent.verify', result, truncated: false, warnings: [], ...over,
});
const result = (status: string, verdicts: unknown[], defects: unknown[] = []) => ({
  status, verdicts, defects, binding: 'transitive: the receipt is stored in capsule.yaml',
});

const show = () => render(<ConsentCheck runId="R1" />);
const button = () => screen.queryByRole('button', { name: /Verify (receipts|again)/ });
const press = () => userEvent.click(button()!);
const outcome = () => screen.getByRole('status');

beforeEach(() => {
  served.state = { state: 'available' };
  served.asked = [];
  consoleRead.mockReset();
});
afterEach(cleanup);

describe('consent check on a server that can run it', () => {
  it('asks for nothing until the button is pressed', () => {
    show();
    expect(served.asked).toContain('console_read_consent_verify');
    expect(button()!.textContent).toBe('Verify receipts');
    expect(consoleRead).not.toHaveBeenCalled();
  });

  it('says how many receipts are intact and withdrawn, and what intact does not mean', async () => {
    consoleRead.mockResolvedValue(answer(result('ok', [verdict(), verdict({ index: 1, consent_id: 'consent-0002', withdrawn: true })])));
    show();
    await press();
    expect(consoleRead.mock.calls[0].slice(0, 2)).toEqual(['consent-verify', { run_id: 'R1' }]);
    await waitFor(() => expect(outcome().textContent).toContain('All 2 receipts intact'));
    expect(outcome().textContent).toContain('1 withdrawn');
    expect(screen.getByText(INTACT_MEANS)).toBeTruthy();
    expect(screen.getByText(/transitive: the receipt is stored/)).toBeTruthy();
    expect(button()!.textContent).toBe('Verify again');
  });

  it('runs from the keyboard', async () => {
    consoleRead.mockResolvedValue(answer(result('ok', [verdict()])));
    show();
    await userEvent.tab();
    expect(document.activeElement).toBe(button());
    await userEvent.keyboard('{Enter}');
    await waitFor(() => expect(outcome().textContent).toContain('All 1 receipt intact'));
  });

  it('keeps the keyboard focus while it runs, and runs once', async () => {
    consoleRead.mockImplementation(() => new Promise<never>(() => {}));
    show();
    const pressed = button()!;
    await userEvent.tab();
    await userEvent.keyboard('{Enter}');
    // Disabled would drop the focus to the page in a browser.
    expect((pressed as HTMLButtonElement).disabled).toBe(false);
    expect(pressed.getAttribute('aria-disabled')).toBe('true');
    expect(pressed.textContent).toContain('Verifying…');
    expect(document.activeElement).toBe(pressed);
    await userEvent.keyboard('{Enter}');
    expect(consoleRead).toHaveBeenCalledTimes(1);
  });

  it('names each receipt that is not intact and why, and never says all are', async () => {
    consoleRead.mockResolvedValue(answer(result(
      'defective',
      [verdict({ digest_matches: false }), verdict({ index: 1, consent_id: 'consent-0002', turn_resolves: false, duplicate_id: true })],
      [{ index: 2, error: 'ConsentRecordError: purpose is missing' }],
    )));
    show();
    await press();
    await waitFor(() => expect(outcome().textContent).toContain('3 of 3 receipts not intact'));
    expect(outcome().textContent).not.toContain('All');
    const reasons = within(screen.getByRole('list', { name: 'Receipts that are not intact' })).getAllByRole('listitem');
    expect(reasons.map((li) => li.textContent)).toEqual([
      '[0] consent-0001: the stored digest does not match the receipt',
      '[1] consent-0002: its turn is not in the conversation; another receipt has the same id',
      '[2] ConsentRecordError: purpose is missing',
    ]);
  });

  it('does not print an address that the answer holds', async () => {
    consoleRead.mockResolvedValue(answer(result('defective', [], [{ index: 0, error: 'bad subject jane.doe@example.org' }])));
    show();
    await press();
    await waitFor(() => expect(outcome().textContent).toContain('1 of 1 receipt not intact'));
    expect(document.body.textContent).not.toContain('jane.doe');
  });

  it('does not print an address written with a full-width sign', async () => {
    consoleRead.mockResolvedValue(answer(result('defective', [], [{ index: 0, error: 'bad subject jane.doe\uFF20example.org' }])));
    show();
    await press();
    await waitFor(() => expect(outcome().textContent).toContain('not intact'));
    expect(document.body.textContent).not.toContain('jane.doe');
  });

  it('counts only "at least" when the server cut a list with defects', async () => {
    consoleRead.mockResolvedValue(answer(result('defective', [verdict({ digest_matches: false })]), { truncated: true }));
    show();
    await press();
    await waitFor(() => expect(outcome().textContent).toContain('At least 1 receipt not intact'));
  });

  it('keeps a defect the server found when the cut list holds none of them', async () => {
    consoleRead.mockResolvedValue(answer(result('defective', [verdict()]), { truncated: true }));
    show();
    await press();
    await waitFor(() => expect(outcome().textContent).toContain('The server found a defect'));
    expect(outcome().textContent).not.toContain('At least 0');
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it('counts no receipts when the stored records are not a list', async () => {
    consoleRead.mockResolvedValue(answer(result('defective', [], [{ index: -1, error: 'consent is not a list' }])));
    show();
    await press();
    await waitFor(() => expect(outcome().textContent).toContain('The stored consent records are not intact'));
    expect(outcome().textContent).not.toContain('1 of 1');
    expect(document.body.textContent).not.toContain('[-1]');
  });

  it('says when the server found no receipts', async () => {
    consoleRead.mockResolvedValue(answer(result('empty', [])));
    show();
    await press();
    await waitFor(() => expect(outcome().textContent).toContain('This run has no consent records.'));
  });

  it('says when the server cut the list', async () => {
    consoleRead.mockResolvedValue(answer(result('ok', [verdict()]), { truncated: true, warnings: ['Fields were withheld.'] }));
    show();
    await press();
    await waitFor(() => expect(outcome().textContent).toContain('The server cut the list'));
    expect(outcome().textContent).not.toContain('All 1 receipt');
    expect(screen.getByText('Fields were withheld.')).toBeTruthy();
  });

  it.each([
    ['no status', { verdicts: [], defects: [] }],
    ['a verdict of another shape', result('ok', [{ index: 0 }])],
    ['ok with a failing verdict', result('ok', [verdict({ digest_matches: false })])],
    ['not an object', 'ok'],
  ])('claims nothing for an answer it cannot read: %s', async (_name, body) => {
    consoleRead.mockResolvedValue(answer(body));
    show();
    await press();
    await waitFor(() => expect(screen.getByRole('alert').textContent).toContain('cannot be read'));
    expect(document.body.textContent).not.toContain('intact.');
    expect(document.body.textContent).not.toMatch(/All \d+ receipt/);
  });

  it('shows a refusal with what to do next', async () => {
    consoleRead.mockRejectedValue(new ServeApiError(403, 'needs scope read'));
    show();
    await press();
    await waitFor(() => expect(screen.getByRole('alert').textContent).toContain('This token may not run this command.'));
    expect(screen.getByRole('alert').textContent).toContain('needs scope read');
  });
});

describe('consent check on a server that cannot run it', () => {
  it('offers no button, says so, and names the flag', () => {
    served.state = { state: 'not-enabled', flag: null };
    show();
    expect(button()).toBeNull();
    expect(screen.getByTestId('consent-check-unavailable').textContent).toContain('This server cannot run this command.');
    expect(screen.getByTestId('consent-check-unavailable').textContent).toContain('--console-read');
  });

  it('offers no button while the server has not answered', () => {
    served.state = { state: 'pending' };
    show();
    expect(button()).toBeNull();
    expect(screen.queryByTestId('consent-check-unavailable')).toBeNull();
  });
});

describe('the consent receipts of a run', () => {
  const receipt = {
    consent_id: 'consent-0001', subject_ref: 'human:fp:9f2c4a1b7e0d5638', purpose: 'dpv:ServiceProvision',
    action: ['dpv:Store'], given_at: '2026-12-01T09:00:00Z', withdrawable: true, receipt_digest: `sha256:${'1'.repeat(64)}`,
  };
  const section = (consent: unknown) => render(
    <ConversationSection
      runId="R1"
      path="~/runs/R1"
      view={readConversation({ run_id: 'R1', capsule_path: '~/runs/R1', manifest: consent === undefined ? {} : { facets: { conversation: { consent } } } } as never)}
    />,
  );
  const line = (name: string) => screen.getByTestId(`conversation-command-consent-${name}`).textContent;

  it('offers the check next to the receipts and keeps its command', () => {
    section([receipt]);
    expect(button()!.textContent).toBe('Verify receipts');
    expect(line('verify')).toBe('nova consent verify --capsule ~/runs/R1');
  });

  it('offers it for a list the page cannot draw, which is what the check is for', () => {
    section('not a list');
    expect(button()).toBeTruthy();
  });

  it('offers no check for a run that stored no receipt', () => {
    section([]);
    expect(button()).toBeNull();
  });

  it('says why the commands that change records are copy only, and shows them', () => {
    section([receipt]);
    expect(line('record')).toBe("nova consent record --capsule ~/runs/R1 --subject '<subject>' --purpose '<purpose>' --scope <scope>");
    expect(line('withdraw')).toBe('nova consent withdraw --capsule ~/runs/R1 --consent-id <consent_id>');
    expect(line('attest')).toBe('nova consent attest --capsule ~/runs/R1 --key <key>');
    expect(document.body.textContent).toContain('The console does not change records yet');
    expect(document.body.textContent).toContain('attest needs your private key');
  });
});
