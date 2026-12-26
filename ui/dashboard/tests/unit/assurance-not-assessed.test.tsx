/**
 * A PASS with categories that were not assessed is never a plain green PASS, and the
 * categories are named — in the compliance panel and in the Risk tab.
 */
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const assureRun = vi.fn();

vi.mock('@/lib/api', async (orig) => ({
  ...(await orig<typeof import('@/lib/api')>()),
  api: {
    assureRun: (...a: unknown[]) => assureRun(...a),
    governanceVocabularies: () => new Promise(() => {}),
  },
}));

import AssurancePanel from '@/components/dashboard/tabs/compliance/AssurancePanel';
import RiskTab from '@/components/dashboard/tabs/RiskTab';

const IDS = Array.from({ length: 10 }, (_, i) => `LLM${String(i + 1).padStart(2, '0')}`);

function body(statuses: string[], over: Record<string, unknown> = {}) {
  const count = (s: string) => statuses.filter((x) => x === s).length;
  return {
    overall_status: count('FAIL') ? 'FAIL' : count('WARN') ? 'WARN' : 'PASS',
    pass_count: count('PASS'),
    warn_count: count('WARN'),
    fail_count: count('FAIL'),
    skip_count: count('SKIP'),
    not_assessed: IDS.filter((_, i) => statuses[i] === 'SKIP'),
    results: statuses.map((status, i) => ({ check_id: IDS[i], category: IDS[i], status, message: 'm' })),
    ...over,
  };
}

const ONE_GAP = body(['SKIP', ...Array(9).fill('PASS')]);
const ALL_GAPS = body(Array(10).fill('SKIP'));
const NO_GAPS = body(Array(10).fill('PASS'));
const FAILED = body(['SKIP', 'FAIL', ...Array(8).fill('PASS')]);

const SURFACES = [
  { name: 'AssurancePanel', element: <AssurancePanel runIds={['run-A']} />, button: 'Run Assurance Checks', field: 'combobox' },
  { name: 'RiskTab', element: <RiskTab />, button: 'Assure', field: 'textbox' },
];

async function verdict(surface: (typeof SURFACES)[number], result: unknown) {
  assureRun.mockResolvedValue(result);
  render(surface.element);
  fireEvent.change(screen.getByRole(surface.field, { name: /run id/i }), { target: { value: 'run-A' } });
  fireEvent.click(screen.getByRole('button', { name: surface.button }));
  return waitFor(() => screen.getByTestId('assure-verdict'));
}

/** What actually colours the badge: a class in one view, an inline style in the other. */
const colour = (chip: HTMLElement) => chip.style.color || chip.className;

beforeEach(() => {
  assureRun.mockReset();
  window.history.replaceState(null, '', '/');
});

describe.each(SURFACES)('$name verdict', (surface) => {
  it('qualifies a PASS that has a gap and names the gap', async () => {
    const chip = await verdict(surface, ONE_GAP);
    expect(chip.textContent).toBe('PASS · 9 of 10 assessed');
    expect(chip.getAttribute('data-tone')).toBe('warning');
    expect(colour(chip)).toContain('status-warning');
    expect(colour(chip)).not.toContain('status-success');
    expect(screen.getByTestId('assure-not-assessed').textContent).toBe('Not assessed: LLM01');
  });

  it('says nothing was assessed when every check was skipped', async () => {
    const chip = await verdict(surface, ALL_GAPS);
    expect(chip.textContent).toBe('Nothing assessed');
    expect(chip.getAttribute('data-tone')).not.toBe('success');
    expect(colour(chip)).not.toContain('status-success');
    expect(screen.getByTestId('assure-not-assessed').textContent).toContain('LLM10');
  });

  it('keeps a plain PASS when every check was assessed', async () => {
    const chip = await verdict(surface, NO_GAPS);
    expect(chip.textContent).toBe('PASS');
    expect(chip.getAttribute('data-tone')).toBe('success');
    expect(colour(chip)).toContain('status-success');
    expect(screen.queryByTestId('assure-not-assessed')).toBeNull();
  });

  it('keeps FAIL and still names the gap', async () => {
    const chip = await verdict(surface, FAILED);
    expect(chip.textContent).toBe('FAIL');
    expect(chip.getAttribute('data-tone')).toBe('failure');
    expect(screen.getByTestId('assure-not-assessed').textContent).toBe('Not assessed: LLM01');
  });

  it('derives the gap from the rows when an older server sends no list', async () => {
    const chip = await verdict(surface, { ...ONE_GAP, not_assessed: undefined });
    expect(chip.getAttribute('data-tone')).toBe('warning');
    expect(screen.getByTestId('assure-not-assessed').textContent).toBe('Not assessed: LLM01');
  });

  it('shows no PASS for a body without any check result', async () => {
    const chip = await verdict(surface, { overall_status: 'PASS' });
    expect(chip.textContent).toBe('No check results');
    expect(chip.getAttribute('data-tone')).not.toBe('success');
  });

  it('explains a FAIL that comes from changed sealed evidence', async () => {
    await verdict(surface, {
      ...ONE_GAP,
      overall_status: 'FAIL',
      integrity: 'digest_mismatch',
      integrity_detail: ['evidence file modified after sealing: trace.jsonl'],
    });
    const line = screen.getByTestId('assure-integrity');
    expect(line.textContent).toContain('differs from what was sealed');
    expect(line.textContent).toContain('trace.jsonl');
  });

  it('does not let a verified seal read as a vouched-for signer', async () => {
    await verdict(surface, { ...ONE_GAP, integrity: 'digests_match', signer_trust: 'self-asserted' });
    const text = screen.getByTestId('assure-integrity').textContent ?? '';
    expect(text).toContain('the seal verifies');
    expect(text).toContain('no trust anchor vouches for who signed');
  });

  it('words a seal that does not verify as a failure', async () => {
    await verdict(surface, {
      ...ONE_GAP,
      overall_status: 'FAIL',
      integrity: 'seal_invalid',
      integrity_detail: ['DSSE signature invalid'],
    });
    const line = screen.getByTestId('assure-integrity');
    expect(line.textContent).toContain('FAIL');
    expect(line.textContent).toContain('DSSE signature invalid');
  });

  it('names what makes the evidence incomplete, and never says it is complete', async () => {
    await verdict(surface, {
      ...ONE_GAP,
      overall_status: 'FAIL',
      completeness: 'incomplete',
      completeness_detail: ['trace.jsonl has 1 unreadable line(s)'],
    });
    const line = screen.getByTestId('assure-completeness');
    expect(line.textContent).toContain('FAIL');
    expect(line.textContent).toContain('trace.jsonl');
  });

  it('words completeness that was not established as unknown', async () => {
    await verdict(surface, { ...ONE_GAP, completeness: 'unknown' });
    expect(screen.getByTestId('assure-completeness').textContent).toContain('unknown');
  });

  it('shows the server error, not "Capsule not found", and no verdict', async () => {
    const error = 'nova assure: redaction-proof.json cannot be used: not valid JSON';
    assureRun.mockResolvedValue({ ok: false, error });
    render(surface.element);
    fireEvent.change(screen.getByRole(surface.field, { name: /run id/i }), { target: { value: 'run-A' } });
    fireEvent.click(screen.getByRole('button', { name: surface.button }));
    await waitFor(() => screen.getByText(error));
    expect(screen.queryByText('Capsule not found')).toBeNull();
    expect(screen.queryByTestId('assure-verdict')).toBeNull();
  });
});
