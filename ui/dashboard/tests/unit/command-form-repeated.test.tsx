/**
 * A repeatable option takes one value per line and is written once for each. The same
 * fixture is parsed by the CLI in tests/serve/test_command_form_repeated_options.py.
 */
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';

import CommandBuilder from '@/components/dashboard/commands/CommandBuilder';
import { buildCommandString, COMMANDS, type CommandDef } from '@/components/dashboard/commands/commandRegistry';
import { readParams } from '@/components/dashboard/commands/consoleRead';
import { plainParams, UPLOAD_OPERATIONS } from '@/components/dashboard/commands/consoleUpload';

interface Case {
  name: string;
  values: Record<string, string>;
  command: string;
}

const CASES = JSON.parse(
  readFileSync(resolve(__dirname, '../../../../tests/fixtures/dashboard/command-form-repeated.json'), 'utf8'),
) as Case[];

const byName = (name: string): CommandDef => COMMANDS.find((c) => c.name === name)!;
const field = (key: string) => document.getElementById(`cmd-field-${key}`)!;
const copy = () => screen.getByRole('button', { name: 'Copy command to clipboard' });

afterEach(cleanup);

describe('a repeatable option in a command form', () => {
  it.each(CASES)('writes $name with each value', ({ name, values, command }) => {
    expect(buildCommandString(byName(name), values)).toBe(command);
  });

  it('takes several lines in the form', () => {
    render(<CommandBuilder cmd={byName('nova annotate submit')} />);
    expect(field('score').tagName).toBe('TEXTAREA');
    fireEvent.change(field('item-id'), { target: { value: 'item-1' } });
    fireEvent.change(field('score'), { target: { value: 'accuracy=1\ntone=pass' } });
    expect(copy().previousElementSibling!.textContent).toContain('--score accuracy=1 --score tone=pass');
  });

  it('keeps Copy off while a required one holds only blank lines', () => {
    render(<CommandBuilder cmd={byName('nova annotate submit')} />);
    fireEvent.change(field('item-id'), { target: { value: 'item-1' } });
    fireEvent.change(field('score'), { target: { value: '\n  \n' } });
    expect(copy()).toBeDisabled();
  });

  it('is never a choice list, which could hold one value only', () => {
    const selects = COMMANDS.flatMap((c) =>
      c.fields.filter((f) => f.type === 'select' && 'multiple' in f && f.multiple).map((f) => `${c.name} ${f.key}`),
    );
    expect(selects).toEqual([]);
  });

  it('is sent to the server as a list, also for one value', () => {
    const name = 'nova replay-equivalence check';
    const operation = UPLOAD_OPERATIONS[name]!;
    const two = plainParams(byName(name), { commutable: 'search\nfetch', idempotent: 'ping' }, operation);
    expect(two.commutable).toEqual(['search', 'fetch']);
    expect(two.idempotent).toEqual(['ping']);
    expect(plainParams(byName(name), { commutable: '\n' }, operation)).not.toHaveProperty('commutable');
    expect(readParams(byName(name), { commutable: 'search' }, { commutable: 'commutable' })).toEqual({
      commutable: ['search'],
    });
  });
});
