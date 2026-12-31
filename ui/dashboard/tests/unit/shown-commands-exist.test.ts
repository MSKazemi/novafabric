// @vitest-environment node
/**
 * Every `nova` command line the console shows names a command the CLI has, with options
 * that command takes. The run actions and the palette were already checked; this reads the
 * syntax tree of every source file, so a panel's own reference line is checked too.
 * The command list is the registry generated from the real CLI (checked by
 * `tests/serve/test_command_registry_coverage.py`).
 *
 * It does not follow variables, and it does not check arguments or option values.
 */
import { readdirSync, readFileSync } from 'node:fs';
import { join, relative } from 'node:path';
import { describe, expect, it } from 'vitest';
import { fault, lines, SRC } from './shownCommands';

/** The registry itself: command descriptions, not lines the console offers. */
const REGISTRY = new Set([
  'components/dashboard/commands/generatedCommands.ts',
  'components/dashboard/commands/commandRegistry.ts',
]);

const FILES = readdirSync(SRC, { recursive: true, encoding: 'utf8' })
  .filter((f) => /\.tsx?$/.test(f) && !f.endsWith('.d.ts'))
  .map((f) => relative(SRC, join(SRC, f)))
  .filter((f) => !REGISTRY.has(f));

describe('the reader of shown lines', () => {
  it('finds a command in a string, a template, JSX text and a novaCommand call', () => {
    const source = "const a = 'nova verify x'; const b = `nova diff ${x} --json`; const c = <p>Run nova list --bogus</p>; novaCommand('nova approve', { options: [force && '--force'] });";
    expect(lines(source, 'tsx')).toEqual(['nova verify x', 'nova diff ‹value› --json', 'nova list --bogus', 'nova approve --force']);
  });

  it('refuses a command the CLI does not have and an option the command does not take', () => {
    expect(fault('nova verify <capsule_dir> --json')).toBeNull();
    expect(fault('nova nonesuch')).toBe('no such command');
    expect(fault('nova verify x --bogus')).toBe('nova verify does not take --bogus');
    expect(fault("nova promote '<asset>' --suite <suite>")).toBe('nova promote is a group of commands');
    expect(fault('nova seal')).toBeNull();
    expect(fault('nova erasure request --run-id x')).toBe('nova erasure request is not implemented');
    expect(fault('nova capture --runner docker python agent.py --epochs 2')).toBeNull();
    expect(fault('nova capture --bogus python agent.py')).toBe('nova capture does not take --bogus');
  });
});

it('every nova command the console shows exists, with options it takes', () => {
  const wrong = FILES.flatMap((file) =>
    lines(readFileSync(join(SRC, file), 'utf8'), file.endsWith('tsx') ? 'tsx' : 'ts')
      .flatMap((line) => {
        const why = fault(line);
        return why ? [`${file}: ${line.slice(0, 90)}  -> ${why}`] : [];
      }));
  expect([...new Set(wrong)]).toEqual([]);
});
