// @vitest-environment node
/**
 * The command beside a palette entry, and the one a "not available here" notice names, can be
 * run once its placeholders are filled: it has every argument and option the CLI requires.
 */
import { describe, expect, it } from 'vitest';
import { COMMANDS } from '@/components/dashboard/commands/commandRegistry';
import { navPaletteCommands } from '@/components/dashboard/paletteCommands';
import { FEATURE_CAPABILITY } from '@/lib/featureGate';
import { NAV_GROUPS } from '@/lib/tabRegistry';
import { commandOf } from './shownCommands';

const BY_NAME = new Map(COMMANDS.map((c) => [c.name, c]));

/** The required arguments and options a line leaves out. */
function left(line: string): string[] {
  const command = BY_NAME.get(commandOf(line) ?? '');
  if (!command) return ['no such command'];
  const words = line.slice(command.name.length).split(' ').filter(Boolean);
  const toggles = new Set(command.fields.filter((f) => f.type === 'toggle').map((f) => f.flag ?? `--${f.key}`));
  let positional = 0;
  for (let i = 0; i < words.length; i += 1) {
    if (!words[i].startsWith('--')) positional += 1;
    else if (!toggles.has(words[i])) i += 1;
  }
  const required = command.fields.filter((f) => f.required);
  return [
    ...required.filter((f) => f.positional).slice(positional).map((f) => f.key),
    ...required.filter((f) => !f.positional).map((f) => f.flag ?? `--${f.key}`).filter((f) => !words.includes(f)),
  ];
}

const NAMED: Array<[where: string, line: string]> = [
  ...navPaletteCommands(NAV_GROUPS, () => {}).map((c): [string, string] => [c.id, c.cli ?? '']),
  ...Object.entries(FEATURE_CAPABILITY).map(([key, gate]): [string, string] => [key, 'cli' in gate ? gate.cli : '']),
].filter((entry): entry is [string, string] => entry[1] !== '');

describe('a named command', () => {
  it('is reported as incomplete when a required option or argument is left out', () => {
    expect(left('nova provenance verify')).toEqual(['--capsule']);
    expect(left('nova provenance verify --capsule CAPSULE_DIR')).toEqual([]);
    expect(left('nova register')).toHaveLength(1);
  });

  it('has every argument and option the CLI requires', () => {
    expect(NAMED.length).toBeGreaterThan(30);
    expect(NAMED.flatMap(([where, line]) => (left(line).length ? [`${where}: "${line}" lacks ${left(line).join(', ')}`] : []))).toEqual([]);
  });
});
