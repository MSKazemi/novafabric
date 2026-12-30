/**
 * The generic command form writes what the user set: a default-on option that is cleared
 * becomes its off flag, and a command with a required value still empty is not offered
 * for copying.
 */
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import CommandBuilder from '@/components/dashboard/commands/CommandBuilder';
import { COMMANDS, type CommandDef } from '@/components/dashboard/commands/commandRegistry';
import { GENERATED_COMMANDS } from '@/components/dashboard/commands/generatedCommands';

afterEach(cleanup);

const byName = (name: string): CommandDef => COMMANDS.find((c) => c.name === name)!;
const open = (name: string) => render(<CommandBuilder cmd={byName(name)} />);
const copy = () => screen.getByRole('button', { name: 'Copy command to clipboard' });
const preview = () => copy().previousElementSibling!.textContent;
const reason = () => screen.queryByTestId('copy-blocked')?.textContent ?? null;
const field = (key: string) => document.getElementById(`cmd-field-${key}`) as HTMLInputElement;
const type = (key: string, value: string) => fireEvent.change(field(key), { target: { value } });

describe('a default-on option that is cleared', () => {
  it('writes capture --no-daemon', () => {
    open('nova capture');
    type('command', 'python agent.py');
    expect(preview()).toContain(' --daemon ');
    fireEvent.click(field('daemon'));
    expect(preview()).toContain(' --no-daemon ');
    expect(preview()).not.toContain(' --daemon ');
  });

  it('writes aibom generate --no-include-datasets', () => {
    open('nova aibom generate');
    fireEvent.click(field('include-datasets'));
    expect(preview()).toBe('nova aibom generate --no-include-datasets');
  });

  it('says on the control which flag clearing it writes', () => {
    open('nova capture');
    expect(screen.getByRole('checkbox', { name: /--no-daemon/ })).toBeChecked();
  });

  it('names each toggle by its option once, not by two labels', () => {
    open('nova capture');
    expect(field('daemon').labels).toHaveLength(1);
    expect(screen.getByRole('checkbox', { name: /^--daemon .*--no-daemon/ })).toBe(field('daemon'));
  });

  it('has an off flag in every generated form that starts it on', () => {
    const on = GENERATED_COMMANDS.flatMap((c) =>
      c.fields.filter((f) => f.type === 'toggle' && f.defaultValue === 'true').map((f) => [c.name, f.key, 'offFlag' in f ? f.offFlag : undefined]),
    );
    expect(on.sort()).toEqual([
      ['nova aibom generate', 'include-datasets', '--no-include-datasets'],
      ['nova capture', 'daemon', '--no-daemon'],
      ['nova kg build', 'validate', '--no-validate'],
      ['nova kg build-provenance', 'validate', '--no-validate'],
    ]);
  });
});

describe('a business parameter named version', () => {
  it('is the third argument of `label set`', () => {
    open('nova label set');
    type('asset', 'summarizer');
    type('label', 'prod');
    type('version', '1.2.0');
    expect(preview()).toBe('nova label set summarizer prod 1.2.0');
  });

  it('is a required field of `toolschema deprecations`', () => {
    expect(byName('nova toolschema deprecations').fields.find((f) => f.key === 'version')?.required).toBe(true);
    open('nova toolschema deprecations');
    type('capsules', 'runs');
    type('tool', 'search');
    type('version', '1.2.0');
    type('deprecated-at', '2026-01-31');
    expect(preview()).toBe(
      'nova toolschema deprecations --capsules runs --tool search --version 1.2.0 --deprecated-at 2026-01-31',
    );
  });
});

describe('a command with a required value still empty', () => {
  it('marks an empty argument and says why Copy is off', () => {
    open('nova label set');
    type('asset', 'summarizer');
    type('label', 'prod');
    expect(preview()).toBe('nova label set summarizer prod ‹version›');
    expect(copy()).toBeDisabled();
    expect(reason()).toBe('Copy is off until you fill in: version.');
    expect(copy().getAttribute('aria-describedby')).toBe(screen.getByTestId('copy-blocked').id);
  });

  it('marks an empty required option where it goes', () => {
    open('nova toolschema deprecations');
    type('capsules', 'runs');
    type('tool', 'search');
    type('deprecated-at', '2026-01-31');
    expect(preview()).toBe(
      'nova toolschema deprecations --capsules runs --tool search --version ‹value› --deprecated-at 2026-01-31',
    );
    expect(copy()).toBeDisabled();
    expect(reason()).toBe('Copy is off until you fill in: --version.');
  });

  it('marks an empty workload of `capture`, after --', () => {
    open('nova capture');
    expect(preview()).toMatch(/ -- ‹Command›$/);
    expect(copy()).toBeDisabled();
    expect(reason()).toBe('Copy is off until you fill in: Command.');
  });

  it.each(['   ', "''"])('treats the workload %j as empty', (value) => {
    open('nova capture');
    type('command', value);
    expect(preview()).toMatch(/ -- ‹Command›$/);
    expect(copy()).toBeDisabled();
  });

  it('treats a required value of spaces as empty', () => {
    open('nova label set');
    type('asset', '   ');
    expect(preview()).toBe('nova label set ‹asset› ‹label› ‹version›');
    expect(reason()).toBe('Copy is off until you fill in: asset, label and version.');
  });

  it('offers Copy, and copies the preview, once the values are there', () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true });
    open('nova capture');
    type('command', 'python agent.py');
    expect(reason()).toBeNull();
    expect(copy()).toBeEnabled();
    fireEvent.click(copy());
    expect(writeText).toHaveBeenCalledWith(preview());
  });

  it('starts a required choice empty on screen too, not on its first value', () => {
    open('nova eval card new');
    expect(field('source').value).toBe('');
    expect(preview()).toContain('--source ‹value›');
    type('source', 'code');
    expect(preview()).toContain('--source code');
  });

  it('keeps Copy off when a later argument would move into an empty earlier one', () => {
    open('nova diff');
    type('ref-b', 'run-b');
    expect(preview()).toMatch(/^nova diff ‹a› run-b /);
    expect(copy()).toBeDisabled();
    expect(reason()).toBe('Copy is off until you fill in: a.');
  });

  it('does not require a value the command has a default for', () => {
    open('nova seal bypass');
    type('capsule-id', 'run-1');
    type('reason', 'x'.repeat(50));
    type('key', 'k.pem');
    type('cert', 'c.pem');
    type('duration', '');
    expect(copy()).toBeEnabled();
  });

  it('marks required in a hand-written form everything the CLI requires', () => {
    const real = new Map(GENERATED_COMMANDS.map((c) => [c.name, c]));
    const offenders = COMMANDS.flatMap((cmd) =>
      (real.get(cmd.name)?.fields ?? []).filter((r) => r.required).flatMap((r) => {
        const at = (c: CommandDef) => c.fields.filter((f) => f.positional);
        const own = r.positional
          ? at(cmd)[at(real.get(cmd.name)!).indexOf(r)]
          : cmd.fields.find((f) => (f.flag ?? `--${f.key}`) === r.flag);
        return own?.required ? [] : [`${cmd.name} ${r.key}`];
      }),
    );
    expect(offenders).toEqual([]);
  });
});

describe('the runner options the capture form has no field for', () => {
  it('points to the CLI help and the operator guide, whatever the runner', () => {
    open('nova capture');
    expect(document.body.textContent).toContain('nova capture --help');
    expect(document.body.textContent).toContain('docs/operator-guide.md');
    fireEvent.change(document.getElementById('cmd-field-runner')!, { target: { value: 'slurm' } });
    expect(document.body.textContent).toContain('nova capture --help');
  });
});
