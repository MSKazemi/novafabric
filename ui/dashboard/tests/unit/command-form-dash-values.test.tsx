/**
 * A value that starts with `-` stays a value. `nova` reads a word that starts with `-` as
 * an option, wherever it stands, unless it follows `--`. The word after an option that
 * takes a value is always that value, so options need nothing.
 */
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import CommandBuilder from '@/components/dashboard/commands/CommandBuilder';
import { buildCommandString, COMMANDS, type CommandDef, type CommandField } from '@/components/dashboard/commands/commandRegistry';
import { shellQuote } from '@/lib/shell';

afterEach(cleanup);

const byName = (name: string): CommandDef => COMMANDS.find((c) => c.name === name)!;
const line = (name: string, values: Record<string, string>) => buildCommandString(byName(name), values);
const defaults = (cmd: CommandDef) => Object.fromEntries(cmd.fields.map((f) => [f.key, f.defaultValue ?? '']));
const visible = (cmd: CommandDef, values: Record<string, string>) =>
  cmd.fields.filter((f) => !f.visibleWhen || values[f.visibleWhen.field] === f.visibleWhen.value);

/** The words of one field when no argument starts with `-`; the workload is written last. */
function plainWords(field: CommandField, value: string): string[] {
  const flag = field.flag ?? `--${field.key}`;
  if (field.type === 'toggle') return value === 'true' ? [flag] : field.offFlag ? [field.offFlag] : [];
  if (!value || field.argv) return [];
  if (field.positional) return [shellQuote(value)];
  return field.runnerOption ? ['--runner-option', shellQuote(`${field.key}=${value}`)] : [flag, shellQuote(value)];
}

function plainLine(cmd: CommandDef, values: Record<string, string>): string {
  const fields = visible(cmd, values);
  // `--` stands before a workload that is set, or required and still empty; an optional empty one writes nothing.
  const workload = fields
    .filter((f) => f.argv && (values[f.key] || f.required))
    .flatMap((f) => ['--', ...(values[f.key] ? [values[f.key]] : [])]);
  return [cmd.name, ...fields.flatMap((f) => plainWords(f, values[f.key])), ...workload].join(' ');
}

const fill = (cmd: CommandDef, value: (f: CommandField, i: number) => string) =>
  Object.fromEntries(cmd.fields.map((f, i) => [f.key, value(f, i)]));

describe('an argument that starts with -', () => {
  it('is written after --, and the options move before it', () => {
    expect(line('nova unregister', { 'asset-ref': '--force' })).toBe('nova unregister -- --force');
    expect(line('nova unregister', { 'asset-ref': '-x@1', force: 'true' })).toBe('nova unregister --force -- -x@1');
  });

  it('takes the other arguments with it, in their order', () => {
    expect(line('nova label set', { asset: 'a', label: '--force', version: '1' })).toBe('nova label set -- a --force 1');
  });

  it('is still quoted, and seen as such when it needs quotes', () => {
    expect(line('nova rollback', { actor: '', 'asset-name': '--to x' })).toBe("nova rollback -- '--to x'");
    expect(line('nova rollback', { actor: '', 'asset-name': '-\nx' })).toBe(String.raw`nova rollback -- $'-\nx'`);
  });

  it('is protected in every command that takes arguments, with every option set', () => {
    const offenders = COMMANDS.filter((c) => c.fields.some((f) => f.positional && !f.argv)).flatMap((cmd) => {
      const args = cmd.fields.filter((f) => f.positional);
      return args.flatMap((dashed) => {
        const values = { ...fill(cmd, (f, i) => (f.type === 'toggle' ? 'true' : `v${i}`)), [dashed.key]: '--force' };
        const options = plainLine({ ...cmd, fields: cmd.fields.filter((f) => !f.positional) }, values);
        const expected = `${options} -- ${args.map((f) => values[f.key]).join(' ')}`;
        const built = buildCommandString(cmd, values);
        return built === expected ? [] : [built];
      });
    });
    expect(offenders).toEqual([]);
  });

  it('is copied as the preview shows it, and a value still missing blocks Copy', () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true });
    render(<CommandBuilder cmd={byName('nova label set')} />);
    const type = (key: string, value: string) =>
      fireEvent.change(document.getElementById(`cmd-field-${key}`)!, { target: { value } });
    const copy = screen.getByRole('button', { name: 'Copy command to clipboard' });
    type('asset', '--force');
    type('version', '1');
    expect(screen.getByTestId('command-preview').textContent).toBe('nova label set -- --force ‹label› 1');
    expect(copy).toBeDisabled();
    type('label', 'prod');
    fireEvent.click(copy);
    expect(writeText).toHaveBeenCalledWith('nova label set -- --force prod 1');
  });
});

describe('each shape of command, with each kind of value that starts with -', () => {
  // [the value, how it is written, whether `nova` would read it as an option]
  const values = [['--force', '--force', true], ['-', '-', false], ['--to x', "'--to x'", true]] as const;

  it.each(values)('one argument: %s', (value, word, dashed) => {
    expect(line('nova register', { 'spec-file': value })).toBe(`nova register ${dashed ? '-- ' : ''}${word}`);
  });

  it.each(values)('two arguments: %s, first and second', (value, word, dashed) => {
    const compare = (a: string, b: string) =>
      line('nova eval compare', { 'baseline-path': a, 'candidate-path': b, alpha: '', 'min-samples': '' });
    const marked = dashed ? '-- ' : '';
    expect(compare(value, 'b.json')).toBe(`nova eval compare ${marked}${word} b.json`);
    expect(compare('a.json', value)).toBe(`nova eval compare ${marked}a.json ${word}`);
  });

  it.each(values)('an argument and options: %s', (value, word, dashed) => {
    expect(line('nova unregister', { 'asset-ref': value, force: 'true', actor: 'me' })).toBe(
      dashed ? `nova unregister --force --actor me -- ${word}` : `nova unregister ${word} --force --actor me`,
    );
  });

  it.each(values)('the command line of capture: %s', (_, word) => {
    // The user types a command line, so the word with a space is quoted as they type it.
    expect(line('nova capture', { command: word })).toBe(`nova capture --runner local --daemon -- ${word}`);
  });
});

describe('a command with no such argument is built as before', () => {
  it('keeps an option value that starts with - after its option', () => {
    expect(line('nova approve', { 'asset-ref': 'x@1', note: '--force' })).toBe('nova approve x@1 --note --force');
  });

  it('keeps a lone -, which is not an option', () => {
    expect(line('nova rollback', { actor: '', 'asset-name': '-' })).toBe('nova rollback -');
  });

  it('keeps the workload of capture, whatever its words start with', () => {
    expect(line('nova capture', { command: '--force -x' })).toMatch(/^nova capture --.* -- --force -x$/);
  });

  it.each<[string, (cmd: CommandDef) => Record<string, string>]>([
    ['its defaults', defaults],
    ['every field set', (cmd) => fill(cmd, (f, i) => (f.type === 'toggle' ? 'true' : f.type === 'select' ? f.options[0] : `v${i}-x`))],
    ['every toggle cleared and only the arguments set', (cmd) => fill(cmd, (f, i) => (f.positional ? `v${i}` : ''))],
  ])('for the whole registry, with %s', (_, valuesOf) => {
    const offenders = COMMANDS.flatMap((cmd) => {
      const values = valuesOf(cmd);
      const built = buildCommandString(cmd, values);
      return built === plainLine(cmd, values) ? [] : [[built, plainLine(cmd, values)]];
    });
    expect(offenders).toEqual([]);
  });
});
