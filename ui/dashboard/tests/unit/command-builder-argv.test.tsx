/**
 * #265 — a copied command must be one the CLI accepts. A command line the user types
 * is argv after `--`, not one quoted word, and a default is the value, not a Python repr.
 */
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';

import CommandBuilder from '@/components/dashboard/commands/CommandBuilder';
import { buildCommandString, COMMANDS, type CommandDef } from '@/components/dashboard/commands/commandRegistry';
import { GENERATED_COMMANDS } from '@/components/dashboard/commands/generatedCommands';

afterEach(cleanup);

const byName = (name: string): CommandDef => COMMANDS.find((c) => c.name === name)!;

describe('commands that take a whole command line', () => {
  it('puts the words after -- and after every option', () => {
    const built = buildCommandString(byName('nova capture'), { command: 'python agent.py', timeout: '60' });
    expect(built).toMatch(/^nova capture .*--timeout 60 .*-- python agent\.py$/);
  });

  it("keeps a quoted argument as one word and the workload's own options after --", () => {
    const built = buildCommandString(byName('nova capture'), { command: "python agent.py --name 'a b'" });
    expect(built.endsWith(" -- python agent.py --name 'a b'")).toBe(true);
  });

  it('does the same for every command whose argument is variadic', () => {
    for (const real of GENERATED_COMMANDS.filter((c) => c.fields.some((f) => f.argv))) {
      const field = byName(real.name).fields.find((f) => f.positional)!;
      expect(buildCommandString(byName(real.name), { [field.key]: 'python agent.py' }), real.name).toMatch(
        / -- python agent\.py$/,
      );
    }
    expect(GENERATED_COMMANDS.filter((c) => c.fields.some((f) => f.argv)).map((c) => c.name).sort()).toEqual([
      'nova capture', 'nova evidence export-selection', 'nova experiment run', 'nova mcp-proxy',
    ]);
  });

  it('writes each capsule of a partial evidence export as its own argument, after the options', () => {
    const built = buildCommandString(byName('nova evidence export-selection'), {
      capsule: "runs/run-1 'runs/run 2'", population: 'runs.txt', key: 'k.pem', output: 'handover.zip',
    });
    expect(built).toBe(
      "nova evidence export-selection --population runs.txt --key k.pem --output handover.zip -- runs/run-1 'runs/run 2'",
    );
  });

  it('shows why a shell expression cannot be copied, and disables Copy', () => {
    render(<CommandBuilder cmd={byName('nova capture')} />);
    fireEvent.change(screen.getByLabelText(/^Command/), { target: { value: 'python a.py && rm x' } });
    expect(screen.getByRole('alert').textContent).toContain('shell syntax');
    expect(screen.getByRole('button', { name: 'Copy command to clipboard' }).hasAttribute('disabled')).toBe(true);
  });
});

describe('hand-written command definitions', () => {
  it('take no positional argument the CLI does not have', () => {
    const real = new Map(GENERATED_COMMANDS.map((c) => [c.name, c]));
    const count = (c: CommandDef) => c.fields.filter((f) => f.positional).length;
    const offenders = COMMANDS.filter((c) => real.has(c.name) && count(c) !== count(real.get(c.name)!)).map((c) => c.name);
    expect(offenders).toEqual([]);
  });

  it('name a runnable command whenever they take an argument, not a command group', () => {
    const real = new Set(GENERATED_COMMANDS.map((c) => c.name));
    const offenders = COMMANDS.filter((c) => !real.has(c.name) && c.fields.some((f) => f.positional)).map((c) => c.name);
    expect(offenders).toEqual([]);
  });
});

describe('generated defaults', () => {
  it('are the values the CLI accepts, never a Python enum repr', () => {
    const diff = byName('nova diff');
    const values = Object.fromEntries(diff.fields.map((f) => [f.key, f.defaultValue ?? '']));
    expect(buildCommandString(diff, { ...values, 'ref-a': 'a', 'ref-b': 'b' })).not.toContain('Format.');
    const offenders = GENERATED_COMMANDS.flatMap((c) =>
      c.fields.filter((f) => f.type === 'select' && f.defaultValue && !f.options.includes(f.defaultValue))
        .map((f) => `${c.name} ${f.key}=${f.defaultValue}`),
    );
    expect(offenders).toEqual([]);
  });
});
