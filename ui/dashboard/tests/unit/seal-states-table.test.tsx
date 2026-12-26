/**
 * Every seal state the verify route answers, and the words each screen shows for it, from
 * tests/fixtures/dashboard/seal-states.json (tests/serve/test_seal_states_table.py checks the
 * same table against the server). Only the two states with no finding may read "Not sealed".
 */
import { cleanup, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { IntegrityPanel } from '@/components/dashboard/tabs/runs/ExplorerPanels';
import CapsuleVerifyPanel from '@/components/dashboard/tabs/seal/CapsuleVerifyPanel';
import { buildTrustChecks, trustVerdict } from '@/components/dashboard/trust/checks';
import { answerOf, sealMark } from '@/lib/runEvidence';
import { api, type CapsuleVerifyResult } from '@/lib/api';

interface Row {
  state: string;
  flags: Record<string, unknown>;
  extra: Record<string, unknown>;
  shows: { evidence_row: string; evidence_headline: string; seal_tab: string; explorer: string; verdict: string };
}

const FIXTURE = join(__dirname, '../../../../tests/fixtures/dashboard/seal-states.json');
const TABLE: Row[] = JSON.parse(readFileSync(FIXTURE, 'utf8'));
const MAY_SAY_NOT_SEALED = ['never-sealed', 'removal-not-checked'];

const answerFor = (row: Row) => ({ ...row.flags, ...row.extra }) as unknown as CapsuleVerifyResult;
const text = () => document.body.textContent ?? '';

afterEach(() => { cleanup(); vi.restoreAllMocks(); });

describe.each(TABLE.map((row) => [row.state, row] as const))('seal state %s', (state, row) => {
  const result = answerFor(row);
  const noFalseNotSealed = (said: string) => {
    if (!MAY_SAY_NOT_SEALED.includes(state)) expect(said).not.toContain('Not sealed');
  };

  it('on the Evidence screen', () => {
    const seal = { status: 'done', value: result } as const;
    const answer = answerOf(seal, { status: 'idle' }, { status: 'idle' });
    expect(sealMark(seal).word).toBe(row.shows.evidence_row);
    expect(answer.title).toContain(row.shows.evidence_headline);
    noFalseNotSealed([sealMark(seal).word, answer.title, ...answer.notes].join(' '));
    // The server's words are under the headline for every answer without a seal.
    if (result.sealed === false && state !== 'never-sealed') expect(answer.notes).toContain(result.message);
  });

  it('on the Seal tab', async () => {
    vi.spyOn(api, 'capsuleVerify').mockResolvedValue(result);
    const user = userEvent.setup();
    render(<CapsuleVerifyPanel runIds={[]} />);
    await user.type(screen.getByRole('combobox', { name: 'Run ID' }), 'R1{Enter}');
    await screen.findAllByText((_, el) => el?.textContent === row.shows.seal_tab);
    noFalseNotSealed(text());
  });

  it('in the capsule explorer, summary and verdict', async () => {
    const user = userEvent.setup();
    render(<IntegrityPanel runId="R1" verify={async () => result} />);
    await user.click(screen.getByRole('button', { name: 'Verify seal' }));
    expect(await screen.findByTestId('integrity-verdict')).toHaveTextContent(row.shows.explorer);
    expect(screen.getByTestId('trust-verdict')).toHaveTextContent(row.shows.verdict);
    expect(trustVerdict(result, buildTrustChecks(result)).headline).toContain(row.shows.verdict);
    noFalseNotSealed(text());
  });
});

it('lists each state once', () => {
  expect(new Set(TABLE.map((row) => row.state)).size).toBe(TABLE.length);
});
