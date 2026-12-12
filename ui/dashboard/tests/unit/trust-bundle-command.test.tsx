/**
 * Trust Center — the offline line for an exported Evidence Bundle (issue #271).
 *
 * Every per-check command is `nova verify --json <capsule_dir>`-style, and the CLI
 * refuses `--json` on a `.zip` (exit 2). An auditor holding the bundle that
 * `nova export-evidence` wrote needs `nova verify <bundle>.zip`. Pinned here:
 * - the bundle command is `nova verify <bundle>.zip`: the placeholder, unquoted,
 *   with no `--json` and no `--strict`, and never the capsule path the view knows;
 * - it renders as a copy-only row (one copy button, nothing that runs or links),
 *   labelled for a bundle exported with `nova export-evidence`, and says that
 *   `--json` is for capsule directories;
 * - the copy button copies exactly that command;
 * - the shareable summary carries the same line.
 * tests/serve/test_trust_center_commands_match_artifact_type.py runs it on a real bundle.
 */
import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { CapsuleVerifyResult } from '@/lib/api';
import {
  BUNDLE_COMMAND_NOTE,
  BUNDLE_PLACEHOLDER,
  bundleVerifyCommand,
  shellQuote,
  trustSummary,
} from '@/components/dashboard/trust/checks';
import TrustChecks from '@/components/dashboard/trust/TrustChecks';
import { GENERATED_COMMANDS } from '@/components/dashboard/commands/generatedCommands';

const RESULT: CapsuleVerifyResult = {
  sealed: true, configured: false, valid: true, signature_ok: true, errors: [],
};

const clipboardDescriptor = Object.getOwnPropertyDescriptor(navigator, 'clipboard');

afterEach(() => {
  if (clipboardDescriptor) Object.defineProperty(navigator, 'clipboard', clipboardDescriptor);
  else Reflect.deleteProperty(navigator, 'clipboard');
});

describe('offline check for an exported Evidence Bundle', () => {
  it('is nova verify on the <bundle>.zip placeholder, with no --json or --strict', () => {
    expect(BUNDLE_PLACEHOLDER).toBe('<bundle>.zip');
    // The shared quoting helper keeps the placeholder readable, as it does <capsule_dir>.
    expect(shellQuote(BUNDLE_PLACEHOLDER)).toBe(BUNDLE_PLACEHOLDER);
    expect(bundleVerifyCommand()).toBe('nova verify <bundle>.zip');
    expect(bundleVerifyCommand()).not.toMatch(/--json|--strict/);
    expect(GENERATED_COMMANDS.find(c => c.name === 'nova verify')).toBeTruthy();
  });

  it('renders copy-only, labelled for nova export-evidence, without the capsule path', () => {
    render(<TrustChecks result={RESULT} runId="R1" capsulePath="/srv/private capsules/R1" />);
    const row = screen.getByTestId('trust-bundle-command');
    expect(row).toHaveTextContent('Exported Evidence Bundle');
    expect(row).toHaveTextContent(BUNDLE_COMMAND_NOTE);
    expect(BUNDLE_COMMAND_NOTE).toContain('nova export-evidence');
    expect(BUNDLE_COMMAND_NOTE).toContain('--json commands are for capsule directories');

    const code = row.querySelectorAll('code');
    expect(code).toHaveLength(1);
    expect(code[0].textContent).toBe('nova verify <bundle>.zip');
    expect(code[0].textContent).not.toContain('--json');

    // Copy-only: a single copy button, no link, no other control.
    const buttons = within(row).getAllByRole('button');
    expect(buttons).toHaveLength(1);
    expect(buttons[0]).toHaveAccessibleName('Copy nova verify <bundle>.zip');
    expect(within(row).queryByRole('link')).toBeNull();
    expect(row.querySelector('a, form, input')).toBeNull();

    // The capsule path the view knows never leaks into the bundle line.
    expect(row.textContent).not.toContain('/srv/');
    expect(row.textContent).not.toContain('private capsules');
  });

  it('copies exactly the bundle command', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText } });
    render(<TrustChecks result={RESULT} runId="R1" capsulePath="/c/R1" />);
    const row = screen.getByTestId('trust-bundle-command');
    await act(async () => {
      fireEvent.click(within(row).getByRole('button', { name: 'Copy nova verify <bundle>.zip' }));
    });
    expect(writeText).toHaveBeenCalledTimes(1);
    expect(writeText).toHaveBeenCalledWith('nova verify <bundle>.zip');
  });

  it('is in the shareable summary too, next to the capsule-directory command', () => {
    const text = trustSummary('R1', RESULT);
    const line = text.split('\n').find(l => l.includes('nova verify <bundle>.zip'));
    expect(line).toBe(
      'For an Evidence Bundle you exported with nova export-evidence (--json is for capsule directories): nova verify <bundle>.zip',
    );
    expect(text).toContain('nova verify --json <capsule_dir>');
  });
});
