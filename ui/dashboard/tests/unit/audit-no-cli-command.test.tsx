/**
 * Some actions have no `nova` command (issuing or revoking a dashboard token): their audit
 * record has an empty `cli_equivalent`, and the tab must not show an empty shell prompt.
 */
import { fireEvent, render, screen, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

const audit = vi.fn();

vi.mock('@/lib/api', () => ({ api: { audit: (...a: unknown[]) => audit(...a) } }));

import AuditTab from '@/components/dashboard/tabs/AuditTab';

const record = (audit_id: string, action: string, cli_equivalent: string) => ({
  audit_id, action, cli_equivalent, result: 'ok', ts: '2026-09-01T00:00:00Z', actor_token_fp: 'fp',
});

const entries = [
  record('1', 'issue_token', ''),
  record('2', 'revoke_token', ''),
  record('3', 'register_asset', 'nova register spec.yaml'),
];

describe('the audit tab', () => {
  it('shows no shell prompt for a record without a command', async () => {
    // The table is virtualised: without a height jsdom draws no row.
    vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockReturnValue(600);
    vi.spyOn(HTMLElement.prototype, 'clientWidth', 'get').mockReturnValue(1024);
    vi.spyOn(HTMLElement.prototype, 'offsetWidth', 'get').mockReturnValue(1024);
    vi.spyOn(HTMLElement.prototype, 'offsetHeight', 'get').mockReturnValue(600);
    audit.mockResolvedValue({ entries, count: entries.length, next_cursor: null });
    const { container } = render(<AuditTab refreshTick={0} />);
    await screen.findByText('$ nova register spec.yaml');
    const prompts = () => Array.from(container.querySelectorAll('span, p'))
      .filter((el) => el.textContent?.trim() === '$');

    expect(prompts()).toEqual([]);
    expect(screen.getAllByText('no CLI command')).toHaveLength(2);

    for (const action of ['issue_token', 'revoke_token']) {
      const row = screen.getByText(action, { selector: 'code' });
      fireEvent.click(row);
      // Once in the row, once in the detail panel that the click opens.
      expect(screen.getAllByText(action, { selector: 'code' })).toHaveLength(2);
      expect(prompts()).toEqual([]);
      expect(screen.getAllByText('no CLI command')).toHaveLength(3);
      fireEvent.click(row);
    }
  });
});
