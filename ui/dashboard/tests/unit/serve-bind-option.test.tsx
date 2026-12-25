/**
 * `nova serve --insecure` allows a bind other than loopback. The form builder offers it as
 * an ordinary unchecked toggle; the first-run guides never write it.
 */
import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import CommandBuilder from '@/components/dashboard/commands/CommandBuilder';
import { COMMANDS } from '@/components/dashboard/commands/commandRegistry';
import { nextStepCommands, readOnlyLinkCommand } from '@/components/dashboard/onboarding/registryCommand';

const serve = COMMANDS.find((c) => c.name === 'nova serve')!;

describe('the nova serve form', () => {
  it('binds to loopback and leaves --insecure unchecked until it is ticked', () => {
    render(<CommandBuilder cmd={serve} />);
    const insecure = screen.getByRole('checkbox', { name: /--insecure/ });
    const line = () => screen.getByRole('button', { name: 'Copy command to clipboard' }).previousElementSibling!.textContent;

    expect(serve.fields.filter((f) => f.key === 'insecure')).toHaveLength(1);
    expect(insecure).not.toBeChecked();
    expect(line()).toContain('--host 127.0.0.1');
    expect(line()).not.toContain('--insecure');

    fireEvent.click(insecure);
    expect(line()).toContain('--insecure');
  });
});

describe('the first-run guides', () => {
  it('write no command that allows another bind', () => {
    const guided = [...Object.values(nextStepCommands('/capsules')), readOnlyLinkCommand()];
    expect(guided.join('\n')).not.toMatch(/--insecure|--host/);
  });
});
