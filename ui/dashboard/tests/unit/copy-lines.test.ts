/**
 * The command lines the dashboard writes outside the Commands tab. Every value is quoted,
 * and one that starts with `-` stays a value, also when it comes from the server.
 */
import { describe, expect, it } from 'vitest';

import { transitionPreview } from '@/components/dashboard/incidents/transitionPreview';
import { buildCommandString, COMMANDS, type CommandDef } from '@/components/dashboard/commands/commandRegistry';
import { GENERATED_COMMANDS } from '@/components/dashboard/commands/generatedCommands';
import { buildActionMeta } from '@/components/dashboard/tabs/runs/actionMeta';
import { examinerLine } from '@/components/dashboard/tabs/compliance/ExaminerPanel';
import { alertTriage, incidentTriage, renderCommand } from '@/components/dashboard/triage/triageModel';
import type { AlertRow, IncidentView, RunSummary } from '@/lib/api';
import type { RunAction } from '@/components/dashboard/tabs/runs/types';
import { diffCliCommand } from '@/components/diff/alignedComparison';
import { mockedDryRunCommand, REPLAY_MODES, replayCommand } from '@/components/replay/modes';
import { bundleVerifyCommand, validateCommand, verifyCommands } from '@/components/dashboard/trust/checks';
import { scopeCliCommands } from '@/lib/lineageScope';
import { novaCommand, orPlaceholder, pathWord, placeholder, quotePath, shellQuote } from '@/lib/shell';

const HOSTILE = '$(touch x); y';

describe('novaCommand', () => {
  it('writes the arguments, then the options that hold', () => {
    expect(novaCommand('nova unregister', { args: ['a@1'], options: [false, null, '--force', ['--actor', 'me']] })).toBe(
      'nova unregister a@1 --force --actor me',
    );
    expect(novaCommand('nova verify', { args: ['d'], options: ['--json'], optionsFirst: true })).toBe('nova verify --json d');
  });

  it('moves every argument behind -- when one starts with -', () => {
    expect(novaCommand('nova diff', { args: ['a', '--force'], options: ['--json'] })).toBe('nova diff --json -- a --force');
    expect(novaCommand('nova rollback', { args: ['-\nx'] })).toBe(String.raw`nova rollback -- $'-\nx'`);
  });

  it('leaves a lone - and an option value that starts with - where they are', () => {
    expect(novaCommand('nova approve', { args: ['-'], options: [['--note', '--force']] })).toBe('nova approve - --note --force');
  });

  it('quotes every value', () => {
    expect(novaCommand('nova approve', { args: [HOSTILE], options: [['--note', "it's"]] })).toBe(
      `nova approve '${HOSTILE}' --note 'it'\\''s'`,
    );
  });

  it('writes a control character as an escape: a terminal acts on it before the shell sees the quotes', () => {
    const cases: [value: string, quoted: string][] = [
      ['x\x15id\r', String.raw`$'x\025id\r'`],
      ['\x1b[201~\x15id\n', String.raw`$'\033[201~\025id\n'`],
      ['\x9b1~', String.raw`$'\302\2331~'`],
      ['\u202eab', String.raw`$'\342\200\256ab'`],
      ["it's\t\\n!\x0077", String.raw`$'it\047s\t\\n\041\\077'`],
    ];
    for (const [value, quoted] of cases) expect(shellQuote(value)).toBe(quoted);
    expect(quotePath('~/a\nb')).toBe(String.raw`~/$'a\nb'`);
  });

  it('keeps ~/ outside the quotes for a path only', () => {
    expect(novaCommand('nova verify', { args: [pathWord('~/my runs/r')] })).toBe("nova verify ~/'my runs/r'");
    expect(novaCommand('nova verify', { args: [pathWord('-r')] })).toBe('nova verify -- -r');
    expect(novaCommand('nova approve', { args: ['~/x'] })).toBe("nova approve '~/x'");
  });

  it('shows a gap for a missing value, and nothing a shell would run inside it', () => {
    expect(novaCommand('nova verify', { args: [pathWord(' ')], options: [['--key', orPlaceholder('', 'key.pem')]] })).toBe(
      "nova verify '<capsule_dir>' --key <key.pem>",
    );
    expect(novaCommand('nova verify', { args: [placeholder('dir-of-$(x);`y`>z')] })).toBe('nova verify <dir-of-__x___y__z>');
  });

  it('quotes a gap that does not end the line: a shell would empty the file named after it', () => {
    const [dir, file] = [placeholder('capsule_dir'), placeholder('file')];
    expect(novaCommand('nova diff', { args: [dir, 'victim.txt'] })).toBe("nova diff '<capsule_dir>' victim.txt");
    expect(novaCommand('nova diff', { args: [dir, file] })).toBe("nova diff '<capsule_dir>' <file>");
    expect(novaCommand('nova verify', { args: ['-r'], options: [['--key', file]] })).toBe("nova verify --key '<file>' -- -r");
    expect(novaCommand('nova verify', { args: [dir], options: ['--json'], optionsFirst: true })).toBe('nova verify --json <capsule_dir>');
    expect(novaCommand('nova seal sign', { args: [{ literal: '<dir>/capsule.yaml' }] })).toBe("nova seal sign '<dir>/capsule.yaml'");
    expect(novaCommand('nova verify', { args: [pathWord('~/r')], options: ['--json'] })).toBe('nova verify ~/r --json');
  });

  it('quotes a value that looks like a gap', () => {
    expect(novaCommand('nova verify', { args: ['<capsule_dir>'] })).toBe("nova verify '<capsule_dir>'");
  });
});

describe('a value from the server', () => {
  const run = (over: Partial<RunSummary>) => ({ run_id: 'r1', capsule_path: '/c/r1', ...over }) as RunSummary;
  const cli = (action: RunAction, over: Partial<RunSummary>) => buildActionMeta({ run: run(over), action })!.cliEquivalent;

  it('cannot become an option or a second command of a run action', () => {
    expect(cli('delete', { run_id: '--force' })).toBe('nova capsule delete --registry default -- --force');
    expect(cli('redact', { capsule_path: HOSTILE })).toBe(`nova redact '${HOSTILE}'`);
    expect(cli('dry-run', { capsule_path: '-r' })).toBe('nova replay --mode forensic --dry-run -- -r');
  });

  it('leaves the lines of a plain run as they were', () => {
    expect(cli('export', {})).toBe(
      'nova export-evidence /c/r1 --output ~/.novafabric/evidence/r1.zip --key ~/.novafabric/keys/signing_key.pem',
    );
    expect(cli('replay', {})).toBe('nova replay /c/r1 --mode forensic');
    expect(cli('dry-run', {})).toBe('nova replay /c/r1 --mode forensic --dry-run');
    expect(cli('delete', {})).toBe('nova capsule delete r1 --registry default');
    expect(cli('redact', { capsule_path: '~/runs/r1' })).toBe('nova redact ~/runs/r1');
  });

  it('cannot become an option in replay, diff, trust or lineage', () => {
    expect(replayCommand(REPLAY_MODES.find((m) => m.id === 'forensic')!, '--force')).toBe('nova replay --mode forensic -- --force');
    expect(mockedDryRunCommand('--force')).toBe('nova replay --dry-run -- --force');
    expect(diffCliCommand('a', '--force', { json: true })).toBe('nova diff --output-format json -- a --force');
    expect(verifyCommands('--force').json).toBe('nova verify --json -- --force');
    expect(verifyCommands('/c/r1').strict).toBe("nova verify --strict --ca-bundle '<ca-bundle.pem>' --tsa-ca-bundle '<tsa-ca.pem>' /c/r1");
    expect(validateCommand('--force')).toBe('nova validate -- --force');
    expect(bundleVerifyCommand()).toBe("nova verify '<bundle>.zip'");
    expect(scopeCliCommands('asset:--force', 2)).toEqual([
      'nova lineage export-graph --ref --force --kind asset --depth 2',
      'nova lineage provenance --kind asset --depth 2 -- --force',
      'nova lineage blast-radius --kind asset --depth 2 -- --force',
    ]);
  });

  it('cannot become an option or run a command in triage and incidents', () => {
    const incident = { id: '--force', status: 'open', run_ids: ['r1'], history: [], title: 't' } as unknown as IncidentView;
    const lines = incidentTriage(incident).commands.map((c) => renderCommand(c, '-dir'));
    expect(lines).toContain('nova incident status -- --force');
    expect(lines).toContain('nova incident export --format aim -- --force');
    expect(lines).toContain('nova verify --json -- -dir');
    expect(transitionPreview(incident, 'reported').command).toBe('nova incident export --format aim -- --force');
    const alert = {
      id: 'a', event_type: 'ops.seal.verify_failed', subject: 'capsule:$(touch x)', outcome: 'emitted', timestamp: '2026-01-01T00:00:00Z',
      attempts: 0, severity: 'high',
    } as unknown as AlertRow;
    expect(alertTriage(alert).commands.map((c) => renderCommand(c, null))).toContain("nova verify '<capsule-dir-of-capsule:__touch x_>' --json");
  });
});

describe('the examiner export', () => {
  it('names the command of the chosen format with the options it takes', () => {
    expect(examinerLine('bagit', '-r')).toBe(
      "nova export-examiner bagit --data-dir '<capsule_dir>' --output-dir ./out -- -r",
    );
    expect(examinerLine('pccp', 'r 1')).toBe(
      "nova export-examiner pccp --baseline 'r 1' --proposed 'r 1' --data-dir '<capsules_dir>' --output ./out/pccp.json",
    );
    expect(examinerLine('iso42001', '')).toBe(
      "nova export-examiner iso42001 --data-dir '<capsules_dir>' --period '<YYYY-MM-DD>/<YYYY-MM-DD>' --output ./out/iso42001.zip",
    );
  });
});

describe('the command registry', () => {
  const byName = (name: string): CommandDef => COMMANDS.find((c) => c.name === name)!;

  it('gives every field of a command its own key', () => {
    const doubled = [...COMMANDS, ...GENERATED_COMMANDS].flatMap((c) =>
      c.fields.filter((f, i) => c.fields.findIndex((g) => g.key === f.key) !== i).map((f) => `${c.name} ${f.key}`),
    );
    expect(doubled).toEqual([]);
  });

  it('keeps the argument and the option capsule-dir of kg ingest apart', () => {
    const ingest = byName('nova kg ingest');
    expect(ingest.fields.filter((f) => f.label.endsWith('capsule-dir')).map((f) => [f.key, f.label])).toEqual([
      ['capsule-dir-argument', 'capsule-dir'], ['capsule-dir', '--capsule-dir'],
    ]);
    const only = (values: Record<string, string>) =>
      buildCommandString(ingest, { path: '', source: '', 'nats-url': '', 'nats-subject': '', ...values });
    expect(only({ 'capsule-dir-argument': 'runs/r1' })).toBe('nova kg ingest runs/r1');
    expect(only({ all: 'true', 'capsule-dir': 'runs' })).toBe('nova kg ingest --all --capsule-dir runs');
  });

  it('writes a scope of mcp serve that starts with - as the same directory the command accepts', () => {
    const line = (scope: string) => buildCommandString(byName('nova mcp serve'), { scope });
    expect(line('-caps')).toBe('nova mcp serve --scope ./-caps');
    expect(line('/c')).toBe('nova mcp serve --scope /c');
  });
});
