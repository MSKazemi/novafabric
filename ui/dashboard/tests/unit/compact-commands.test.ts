// generatedCommands.ts stores a short form of the CLI; what the rest of the dashboard
// sees must be the full CommandDef. The Python side of the same contract is
// tests/serve/test_command_registry_coverage.py.
import { describe, expect, it } from 'vitest';
import { expandCommands } from '@/components/dashboard/commands/compactCommands';
import { GENERATED_COMMANDS } from '@/components/dashboard/commands/generatedCommands';

describe('expandCommands', () => {
  it('restores everything the short form leaves out', () => {
    expect(
      expandCommands(
        [['seal sign', 'audit', 'Sign a capsule.', [
          ['capsule-dir', '', { required: true }],
          ['command', 'What to run.', { argv: true }],
          ['--dry-run', '', { type: 'toggle' }],
          ['--level', 'How much.', { type: 'select', defaultValue: '', options: ['', 'low'] }],
        ]]],
        { docsPath: '/docs/cli-reference/' },
      ),
    ).toEqual([{
      id: 'nova-seal-sign',
      name: 'nova seal sign',
      journey: 'audit',
      description: 'Sign a capsule.',
      fields: [
        { key: 'capsule-dir', label: 'capsule-dir', type: 'text', hint: 'Positional argument <capsule_dir>.', positional: true, required: true },
        { key: 'command', label: 'command', type: 'text', hint: 'What to run.', positional: true, argv: true },
        { key: 'dry-run', label: '--dry-run', type: 'toggle', hint: 'Option --dry-run.', flag: '--dry-run' },
        { key: 'level', label: '--level', type: 'select', hint: 'How much.', flag: '--level', defaultValue: '', options: ['', 'low'] },
      ],
      docsPath: '/docs/cli-reference/',
      generated: true,
    }]);
  });

  it('gives every generated command an id, a description and complete fields', () => {
    expect(GENERATED_COMMANDS.length).toBeGreaterThan(200);
    expect(new Set(GENERATED_COMMANDS.map((c) => c.id)).size).toBe(GENERATED_COMMANDS.length);
    for (const c of GENERATED_COMMANDS) {
      expect(c.description, c.name).not.toBe('');
      for (const f of c.fields) {
        expect(f.hint, `${c.name} ${f.key}`).not.toBe('');
        expect(Boolean(f.positional), `${c.name} ${f.key}`).toBe(!f.flag);
      }
    }
  });
});
