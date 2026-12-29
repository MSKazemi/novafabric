/**
 * The `nova evidence` commands the console does not run: each signs with a private key on the
 * host or needs a file the user holds, so the screen shows the line to copy and says why.
 * tests/unit/run-evidence.test.tsx holds this list to the CLI registry.
 */
import { novaCommand, orPlaceholder, placeholder, type CommandWord } from './shell';

export interface TerminalCommand {
  name: string;
  what: string;
  /** Why it is copy only. */
  reason: string;
  /** The line to copy; `runId` is '' while none is typed. */
  line: (runId: string) => string;
}

export interface TerminalGroup {
  title: string;
  commands: readonly TerminalCommand[];
}

const run = (id: string): CommandWord => orPlaceholder(id, 'run_id');
const KEY = ['--key', placeholder('key.pem')] as const;
const out = (name: string) => ['--output', placeholder(name)] as const;

export const TERMINAL_GROUPS: readonly TerminalGroup[] = [
  {
    title: 'For an auditor: samples',
    commands: [
      {
        name: 'nova evidence sample-index',
        what: 'Sign which runs were sampled for review.',
        reason: 'It signs with a private key on the host.',
        line: () => novaCommand('nova evidence sample-index', {
          options: [
            ['--population', placeholder('population.txt')], KEY, out('sample-index.json'),
            ['--bundle', placeholder('bundle.zip')], ['--size', placeholder('n')], ['--seed', placeholder('seed')],
          ],
        }),
      },
      {
        name: 'nova evidence verify-sample',
        what: 'Check a sample index and its bundles.',
        reason: 'It needs the index file and a folder of bundles, and the console cannot upload them.',
        line: () => novaCommand('nova evidence verify-sample', {
          args: [placeholder('sample-index.json')],
          options: [['--bundle-dir', placeholder('bundle_dir')], ['--public-key', placeholder('signer.pub.pem')]],
        }),
      },
      {
        name: 'nova evidence export-selection',
        what: 'Hand over some of the runs in scope, and say what is left out.',
        reason: 'It signs a new bundle with a private key on the host.',
        line: () => novaCommand('nova evidence export-selection', {
          args: [placeholder('capsule_dir')],
          options: [['--population', placeholder('population.txt')], KEY, out('selection.zip')],
        }),
      },
    ],
  },
  {
    title: 'For a court: custody',
    commands: [
      {
        name: 'nova evidence bind-custody',
        what: 'Build the chain-of-custody block of the run.',
        reason: 'It signs with a private key on the host and states who holds the evidence.',
        line: (id) => novaCommand('nova evidence bind-custody', {
          args: [run(id)], options: [KEY, out('custody.json')],
        }),
      },
      {
        name: 'nova evidence check-admissibility',
        what: 'Run the five-point check on a custody block.',
        reason: 'It needs a custody block file you hold, and the console cannot upload it.',
        line: (id) => novaCommand('nova evidence check-admissibility', {
          args: [placeholder('custody.json')],
          options: [['--capsule', run(id)], ['--pubkey', placeholder('signer.pub.pem')]],
        }),
      },
    ],
  },
  {
    title: 'Kubernetes audit records',
    commands: [
      {
        name: 'nova evidence k8s-audit import',
        what: 'Sign a statement about an exported Kubernetes audit log (experimental).',
        reason: 'It signs with a private key on the host, from an audit log you hold.',
        line: () => novaCommand('nova evidence k8s-audit import', {
          options: [
            ['--audit', placeholder('audit.jsonl')], ['--namespace', placeholder('namespace')], KEY,
            out('k8s-audit.intoto.json'),
          ],
        }),
      },
      {
        name: 'nova evidence k8s-audit verify',
        what: 'Check a Kubernetes audit statement under a key you trust (experimental).',
        reason: 'It needs the signed statement and its sources, and the console cannot upload them.',
        line: () => novaCommand('nova evidence k8s-audit verify', {
          args: [placeholder('k8s-audit.intoto.json')],
          options: [['--pubkey', placeholder('signer.pub.pem')], ['--audit', placeholder('audit.jsonl')]],
        }),
      },
      {
        name: 'nova evidence k8s-audit bind',
        what: 'Report what the audit evidence shows about each recorded MCP tool call (experimental).',
        reason: 'It needs the signed statement and its sources, and the console cannot upload them.',
        line: () => novaCommand('nova evidence k8s-audit bind', {
          args: [placeholder('capsule_dir')],
          options: [
            ['--statement', placeholder('k8s-audit.intoto.json')], ['--pubkey', placeholder('signer.pub.pem')],
            ['--audit', placeholder('audit.jsonl')], ['--otlp', placeholder('trace.json')],
          ],
        }),
      },
    ],
  },
  {
    title: 'Replay and Run:ai records',
    commands: [
      {
        name: 'nova evidence attest-replay',
        what: 'Replay the run and sign what happened.',
        reason: 'It runs a replay and signs with a private key on the host.',
        line: (id) => novaCommand('nova evidence attest-replay', { args: [run(id)], options: [KEY] }),
      },
      {
        name: 'nova evidence runai import',
        what: 'Sign a statement about one workload from Run:ai exports.',
        reason: 'It signs with a private key on the host, from export files you hold.',
        line: () => novaCommand('nova evidence runai import', {
          options: [
            ['--workloads', placeholder('workloads.json')], ['--audit', placeholder('audit.json')],
            ['--source-version', placeholder('version')], ['--cluster-id', placeholder('cluster')],
            ['--project-id', placeholder('project')], ['--workload-id', placeholder('workload')],
            ['--audit-entity-type', placeholder('type')], KEY, out('runai.intoto.json'),
          ],
        }),
      },
      {
        name: 'nova evidence runai verify',
        what: 'Check a Run:ai statement under a key you trust.',
        reason: 'It needs the signed statement file you hold. This screen uploads none; its form in the Commands tab can (experimental).',
        line: () => novaCommand('nova evidence runai verify', {
          args: [placeholder('runai.intoto.json')],
          options: [
            ['--pubkey', placeholder('signer.pub.pem')], ['--workloads', placeholder('workloads.json')],
            ['--audit', placeholder('audit.json')], ['--capsule', placeholder('capsule_dir')],
          ],
        }),
      },
    ],
  },
];

export const TERMINAL_COMMANDS: readonly TerminalCommand[] = TERMINAL_GROUPS.flatMap((g) => g.commands);
