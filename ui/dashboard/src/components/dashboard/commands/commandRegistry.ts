import { looksLikeOption, shellQuote, splitCommandLine } from '../../../lib/shell';
import { linesOf } from './compactCommands';
import { GENERATED_COMMANDS } from './generatedCommands';

export type FieldType = 'text' | 'number' | 'select' | 'toggle';
export type Journey = 'debug' | 'govern' | 'audit' | 'infra';

// `flag` overrides the emitted option string. When absent, the builder falls
// back to `--${key}` (the historic behaviour used by the hand-curated defs).
// Generated defs always set `flag` so the exact CLI option name is preserved
// even when it differs from the field key (e.g. key `output-dir` → `--output-dir`).
export type CommandField =
  | { key: string; label: string; type: 'text' | 'number' | 'toggle'; offFlag?: string; required?: boolean; positional?: boolean; argv?: boolean; multiple?: boolean; defaultValue?: string; suggestions?: string[]; hint: string; runnerOption?: boolean; flag?: string; visibleWhen?: { field: string; value: string }; sectionBefore?: string }
  | { key: string; label: string; type: 'select'; required?: boolean; positional?: boolean; argv?: boolean; multiple?: false; defaultValue?: string; options: string[]; hint: string; runnerOption?: boolean; flag?: string; visibleWhen?: { field: string; value: string }; sectionBefore?: string };

export interface CommandDef {
  id: string;
  name: string;
  journey: Journey;
  description: string;
  fields: CommandField[];
  /** Path on https://novafabric.ai, rendered as an external link (ADR-0299). */
  docsPath: string;
  nativeTabNote?: string;
  /** True for defs derived automatically from the Typer app (vs. hand-curated). */
  generated?: boolean;
}

/** One word group of the command; `missing` is a value the user still has to give. */
export interface CommandPart {
  text: string;
  missing?: CommandField;
}

/**
 * Options whose command hands the value to a second parser, which refuses one that starts
 * with `-`. The value is a directory, and `./-name` names the same one.
 */
const READ_TWICE: ReadonlySet<string> = new Set(['nova mcp serve --scope']);

/** A value as it is written after its flag. */
function optionValue(cmd: CommandDef, flag: string, value: string): string {
  return looksLikeOption(value) && READ_TWICE.has(`${cmd.name} ${flag}`) ? `./${value}` : value;
}

/**
 * The command as the form shows it. A required value that is empty stays in its place as
 * `‹name›` (not `<name>`, which a shell reads as a redirect), and so does an empty
 * argument that a later one would otherwise move into.
 *
 * `nova` reads a word that starts with `-` as an option wherever it stands, unless it
 * follows `--`. If an argument starts so, all arguments go last, after `--`. An option's
 * value needs nothing: the word after the option is always its value.
 */
export function commandParts(cmd: CommandDef, values: Record<string, string>): CommandPart[] {
  const parts: CommandPart[] = [{ text: cmd.name }];
  // A command line the user typed: it goes last, after `--`, one word per argument.
  const workload: CommandPart[] = [];
  // Empty optional arguments so far: a gap only if a later argument is given.
  let skipped: CommandField[] = [];
  const args: CommandPart[] = [];
  let dashed = false;
  const argument = (part: CommandPart) => {
    const added = [...skipped.map((f) => ({ text: `‹${f.label}›`, missing: f })), part];
    parts.push(...added);
    args.push(...added);
    skipped = [];
  };

  for (const field of cmd.fields) {
    // Skip fields whose visibility condition is not met
    if (field.visibleWhen && values[field.visibleWhen.field] !== field.visibleWhen.value) {
      continue;
    }

    const val = values[field.key] ?? field.defaultValue ?? '';
    const flag = field.flag ?? `--${field.key}`;

    if (field.type === 'toggle') {
      if (val === 'true') parts.push({ text: flag });
      else if (field.offFlag) parts.push({ text: field.offFlag });
    } else if (field.argv) {
      const split = val.trim() ? splitCommandLine(val) : null;
      if (split?.ok && split.argv[0]) workload.push(...split.argv.map((word) => ({ text: shellQuote(word) })));
      // A line that cannot be split is reported by commandLineError instead.
      else if (field.required && split?.ok !== false) workload.push({ text: `‹${field.label}›`, missing: field });
    } else if (field.multiple) {
      const each = linesOf(val);
      for (const line of each) parts.push({ text: `${flag} ${shellQuote(optionValue(cmd, flag, line))}` });
      if (!each.length && field.required) parts.push({ text: `${flag} ‹value›`, missing: field });
    } else if (field.required && !val.trim()) {
      const text = field.positional ? `‹${field.label}›` : `${flag} ‹value›`;
      if (field.positional) argument({ text, missing: field });
      else parts.push({ text, missing: field });
    } else if (!val) {
      if (field.positional) skipped.push(field);
    } else if (field.positional) {
      dashed ||= looksLikeOption(val);
      argument({ text: shellQuote(val) });
    } else if (field.runnerOption) {
      parts.push({ text: `--runner-option ${shellQuote(`${field.key}=${val}`)}` });
    } else {
      parts.push({ text: `${flag} ${shellQuote(optionValue(cmd, flag, val))}` });
    }
  }

  const last = dashed ? [...args, ...workload] : workload;
  if (!last.length) return parts;
  return [...parts.filter((p) => !last.includes(p)), { text: '--' }, ...last];
}

export function buildCommandString(
  cmd: CommandDef,
  values: Record<string, string>,
): string {
  return commandParts(cmd, values).filter((p) => !p.missing).map((p) => p.text).join(' ');
}

/** Why a typed command line cannot be written literally, or null when it can. */
export function commandLineError(cmd: CommandDef, values: Record<string, string>): string | null {
  for (const field of cmd.fields) {
    const val = field.argv ? (values[field.key] ?? '') : '';
    if (!val.trim()) continue;
    const split = splitCommandLine(val);
    if (!split.ok) return split.error;
  }
  return null;
}

const CURATED_COMMANDS: readonly CommandDef[] = [
  // ── Debug & Investigate ────────────────────────────────────────────────
  {
    id: 'nova-capture',
    name: 'nova capture',
    journey: 'debug',
    description: 'Run a command under NovaFabric capture — records the full execution as a Run Capsule including model calls, tool calls, trace events, environment snapshot, and exit code.',
    fields: [
      {
        key: 'command', label: 'Command', type: 'text', required: true, positional: true,
        suggestions: [
          'python your_agent.py',
          'uv run python your_agent.py',
          'python -m your_module',
          'node agent.js',
          'bash run_agent.sh',
        ],
        hint: 'The command to run. NovaFabric wraps it and captures all activity.',
      },
      { key: 'runner', label: '--runner', type: 'select', options: ['local', 'docker', 'kubernetes', 'slurm', 'pbs', 'lsf'], defaultValue: 'local', hint: 'Execution environment. Docker/Kubernetes/Slurm/PBS/LSF require additional cluster config. Only the Docker options image, network, workdir and user have a field here: for --runner-option see nova capture --help, and docs/operator-guide.md for the keys each runner reads. Add the others in your terminal.' },
      { key: 'timeout', label: '--timeout', type: 'number', hint: 'Seconds before capture aborts. Default: 600 for local, docker and kubernetes; slurm, lsf and pbs wait longer.' },
      { key: 'image', label: '--runner-option image', type: 'text', runnerOption: true,
        visibleWhen: { field: 'runner', value: 'docker' },
        sectionBefore: 'Docker runner options',
        hint: 'Required for Docker runner. Fully-qualified image reference with novafabric pip-installed (e.g. myorg/agent-runtime:abc1234). The container must have novafabric installed — see Capture tab for a starter Dockerfile.' },
      { key: 'network', label: '--runner-option network', type: 'text', runnerOption: true,
        visibleWhen: { field: 'runner', value: 'docker' },
        hint: 'Docker network to attach (e.g. bridge, host, my-net). Defaults to Docker bridge. host is allowed but discouraged.' },
      { key: 'workdir', label: '--runner-option workdir', type: 'text', runnerOption: true,
        visibleWhen: { field: 'runner', value: 'docker' },
        hint: "Override the container working directory. Defaults to the image's WORKDIR." },
      { key: 'user', label: '--runner-option user', type: 'text', runnerOption: true,
        visibleWhen: { field: 'runner', value: 'docker' },
        hint: 'Run as this user:group (e.g. 1000:1000). Recommended to prevent root-owned capsule files in the mounted volume.' },
      { key: 'asset', label: '--asset', type: 'text',
        sectionBefore: 'Asset status enforcement (optional)',
        hint: 'Named asset to check before capture starts (e.g. my-agent@v1). Use with --require-asset-status or --warn-if-asset-status.' },
      { key: 'require-asset-status', label: '--require-asset-status', type: 'text',
        hint: 'Comma-separated statuses the asset must be in to allow capture (e.g. staging,production). Blocks if not satisfied.' },
      { key: 'warn-if-asset-status', label: '--warn-if-asset-status', type: 'text',
        hint: 'Comma-separated statuses that emit a warning but do not block capture (e.g. development).' },
    ],
    docsPath: '/docs/cli-reference/',
  },
  {
    id: 'nova-replay',
    name: 'nova replay',
    journey: 'debug',
    description: 'Check a Run Capsule, or re-run its workload. forensic, semantic and exact execute nothing; mocked and intervention re-run your code, serving supported model and tool calls from the capsule, while other calls run live.',
    fields: [
      { key: 'capsule', label: 'capsule', type: 'text', required: true, positional: true, hint: 'The run_id or capsule path to replay.' },
      { key: 'mode', label: '--mode', type: 'select', options: ['forensic', 'mocked', 'semantic', 'exact', 'intervention'], defaultValue: 'forensic', hint: 'forensic: read-only inspection. mocked: re-runs the workload, which may use the network and have side effects. semantic: similarity of the recorded responses. exact: eligibility check. intervention: re-runs with the changes in --intervention-file (experimental).' },
    ],
    docsPath: '/docs/cli-reference/',
    nativeTabNote: 'Forensic and dry-run replay are also available from the Runs tab → "Replay" button.',
  },
  {
    id: 'nova-diff',
    name: 'nova diff',
    journey: 'debug',
    description: 'Compare two Run Capsules, two asset versions or, with --cycles, two assessment cycles. Both arguments must be of the same kind.',
    fields: [
      { key: 'ref-a', label: 'a', type: 'text', positional: true, hint: 'First capsule path, run_id or asset name@version (baseline).' },
      { key: 'ref-b', label: 'b', type: 'text', positional: true, hint: 'Second one, of the same kind (candidate).' },
    ],
    docsPath: '/docs/cli-reference/',
    nativeTabNote: 'You can also diff runs visually in the Diff tab → or use "Compare" from the Runs tab.',
  },
  {
    id: 'nova-verify',
    name: 'nova verify',
    journey: 'debug',
    description: 'Verify a Run Capsule\'s NovaSeal signature — checks DSSE envelope (ECDSA P-256), RFC 3161 timestamp, and Merkle log inclusion. Requires NovaSeal config (ADR-0041).',
    fields: [
      { key: 'capsule-dir', label: 'capsule-dir', type: 'text', required: true, positional: true, hint: 'Capsule directory or run_id to verify.' },
    ],
    docsPath: '/docs/cli-reference/',
    nativeTabNote: 'Evidence bundles can also be verified from the Evidence tab.',
  },
  {
    id: 'nova-run-show',
    name: 'nova run show',
    journey: 'debug',
    description: 'Show a parent capsule of a distributed run, optionally with the tree of its child capsules (Phase 3, ADR-0044).',
    fields: [
      { key: 'capsule-dir', label: 'capsule-dir', type: 'text', required: true, positional: true, hint: 'Parent capsule directory, or a spool directory together with --run-id.' },
      { key: 'with-children', label: '--with-children', type: 'toggle', hint: 'Show the child capsules as a tree.' },
    ],
    docsPath: '/docs/cli-reference/',
    nativeTabNote: 'The parent/child capsule tree is also visible in the Runs tab → run detail → "children" view.',
  },
  {
    id: 'nova-run-validate-distributed',
    name: 'nova run validate-distributed',
    journey: 'debug',
    description: 'Report the status of a distributed run from its parent capsule: complete, failed, partially complete or running. It compares the parent\'s child counts and does not open the child capsules.',
    fields: [
      { key: 'capsule-dir', label: 'capsule-dir', type: 'text', required: true, positional: true, hint: 'Parent capsule directory, or a spool directory together with --parent-run-id.' },
    ],
    docsPath: '/docs/cli-reference/',
  },
  {
    id: 'nova-report',
    name: 'nova report',
    journey: 'debug',
    description: 'Generate an inventory report of the assets in the registry. It does not report on a run.',
    fields: [
      { key: 'format', label: '--format', type: 'select', options: ['markdown', 'json', 'html', 'pdf'], defaultValue: 'markdown', hint: 'Output format. pdf needs --output and the compliance extra.' },
      { key: 'output', label: '--output', type: 'text', hint: 'File path to write the report. Defaults to stdout.' },
    ],
    docsPath: '/docs/cli-reference/',
  },

  // ── Govern & Promote ──────────────────────────────────────────────────
  {
    id: 'nova-register',
    name: 'nova register',
    journey: 'govern',
    description: 'Register a new asset version from a YAML spec file. The spec is validated against asset-spec.schema.json before writing.',
    fields: [
      { key: 'spec-file', label: 'spec-file', type: 'text', required: true, positional: true, hint: 'Path to the asset spec YAML (e.g. ./specs/summarizer-v2.yaml).' },
    ],
    docsPath: '/docs/cli-reference/',
    nativeTabNote: 'You can also register assets from the Registry tab → "+ Register asset"',
  },
  {
    id: 'nova-validate',
    name: 'nova validate',
    journey: 'govern',
    description: 'Validate an asset spec YAML, a capsule directory or a replay directory. Nothing is written to the registry.',
    fields: [
      { key: 'spec-file', label: 'path', type: 'text', required: true, positional: true, hint: 'Path to the asset spec YAML, capsule directory or replay directory.' },
    ],
    docsPath: '/docs/cli-reference/',
  },
  {
    id: 'nova-suggest-register',
    name: 'nova suggest-register',
    journey: 'govern',
    description: 'Auto-suggest asset registration specs from captured Run Capsules — inspects model/tool metadata and emits ready-to-use YAML stubs.',
    fields: [
      { key: 'capsule-ref', label: 'capsule', type: 'text', positional: true, hint: 'Capsule directory or run_id to inspect. Omit to look at the ten most recent runs.' },
    ],
    docsPath: '/docs/cli-reference/',
    nativeTabNote: 'Suggestions are also shown in the Registry tab → "Suggestions" banner.',
  },
  {
    id: 'nova-eval',
    name: 'nova eval run',
    journey: 'govern',
    description: 'Run one eval suite against a capsule directory.',
    fields: [
      { key: 'capsule-path', label: 'capsule-path', type: 'text', required: true, positional: true, hint: 'Capsule directory to evaluate.' },
      { key: 'suite', label: '--suite', type: 'text', required: true, hint: 'Suite to run (e.g. novafabric-smoke-v1). `nova eval list` shows the installed ones.' },
      { key: 'output', label: '--output', type: 'text', hint: 'Path to write the EvalResult JSON.' },
    ],
    docsPath: '/docs/cli-reference/',
    nativeTabNote: 'Eval suites can also be run from the Registry tab → asset detail → "Run eval", or from the Governance tab.',
  },
  {
    id: 'nova-promote-direct',
    name: 'nova promote direct',
    journey: 'govern',
    description: 'Promote an asset to a new lifecycle status without a second person. A move to production is refused unless the promote_direct policy action allows it (ADR-0312).',
    fields: [
      { key: 'asset-ref', label: 'asset@version', type: 'text', required: true, positional: true, hint: 'Asset name and version to promote (e.g. summarizer-v2@0.4.1).' },
      { key: 'to', label: '--to', type: 'select', required: true, options: ['development', 'validated', 'pending_approval', 'staging', 'production', 'archived'], defaultValue: 'staging', hint: 'Target lifecycle stage.' },
    ],
    docsPath: '/docs/cli-reference/',
    nativeTabNote: 'Promotion is also available from the Registry tab → asset detail → "Promote".',
  },
  {
    id: 'nova-approve',
    name: 'nova approve',
    journey: 'govern',
    description: 'Record a sign-off for an asset version that is in pending_approval. It is not a promotion gate by itself: use a policy, or "nova promote propose" and "nova promote approve".',
    fields: [
      { key: 'asset-ref', label: 'asset@version', type: 'text', required: true, positional: true, hint: 'Asset name and version to approve (e.g. summarizer-v2@0.4.1).' },
      { key: 'note', label: '--note', type: 'text', hint: 'Approval note.' },
    ],
    docsPath: '/docs/cli-reference/',
  },
  {
    id: 'nova-rollback',
    name: 'nova rollback',
    journey: 'govern',
    description: 'Atomically rollback an asset to its previous production version — archives the current production version and re-promotes the prior one.',
    fields: [
      { key: 'asset-name', label: 'asset-name', type: 'text', required: true, positional: true, hint: 'Asset name, without a version (e.g. summarizer-v2). Use --to for a specific version.' },
    ],
    docsPath: '/docs/cli-reference/',
  },
  {
    id: 'nova-unregister',
    name: 'nova unregister',
    journey: 'govern',
    description: 'Hard-delete an asset version from the registry. Blocked if the asset is in staging, production, or pending_approval unless --force is provided. Deletion is permanent and logged in the audit trail.',
    fields: [
      { key: 'asset-ref', label: 'asset@version', type: 'text', required: true, positional: true, hint: 'Asset name and version to unregister (e.g. summarizer-v2@0.4.1).' },
      { key: 'force', label: '--force', type: 'toggle', hint: 'Override status guard — allows deletion of staging/production/pending_approval assets. Use with caution.' },
    ],
    docsPath: '/docs/cli-reference/',
    nativeTabNote: 'Unregister is also available from the Registry tab → asset detail → "Unregister" button.',
  },
  {
    id: 'nova-promote-propose',
    name: 'nova promote propose',
    journey: 'govern',
    description: 'Open a registry maker-checker proposal (ADR-0058/ADR-0312). The proposal is Ed25519-signed with the keyring key for --identity and verified against the signer trust list; a different bound identity must run "nova promote approve" before the promotion takes effect.',
    fields: [
      { key: 'asset-ref', label: 'asset@version', type: 'text', required: true, positional: true, hint: 'Asset name and version to propose for promotion (e.g. summarizer-v2@0.4.1).' },
      { key: 'to', label: '--to', type: 'select', required: true, options: ['development', 'validated', 'pending_approval', 'staging', 'production', 'archived'], defaultValue: 'production', hint: 'Target lifecycle stage.' },
      { key: 'identity', label: '--identity', type: 'text', required: true, hint: 'Your signer identity: a key created with "nova promote keygen" and bound to you in the signer trust list (required, no default).' },
    ],
    docsPath: '/docs/cli-reference/',
  },
  {
    id: 'nova-promote-approve',
    name: 'nova promote approve',
    journey: 'govern',
    description: 'Approve the open registry promotion proposal (ADR-0058/ADR-0312). Both signatures are verified against the signer trust list and the approver must be a different bound identity than the proposer; then the promotion executes.',
    fields: [
      { key: 'asset-ref', label: 'asset@version', type: 'text', required: true, positional: true, hint: 'Asset name and version to approve (e.g. summarizer-v2@0.4.1).' },
      { key: 'identity', label: '--identity', type: 'text', required: true, hint: 'Your signer identity: a key created with "nova promote keygen" and bound to you as an approver in the signer trust list (required, no default).' },
    ],
    docsPath: '/docs/cli-reference/',
  },
  {
    id: 'nova-eval-compare',
    name: 'nova eval compare',
    journey: 'govern',
    description: 'Compare two EvalResult JSON files and report regressions. Exits 1 on a regression and 2 when the files cannot be compared.',
    fields: [
      { key: 'baseline-path', label: 'baseline.json', type: 'text', required: true, positional: true, hint: 'Path to the baseline EvalResult JSON.' },
      { key: 'candidate-path', label: 'candidate.json', type: 'text', required: true, positional: true, hint: 'Path to the candidate EvalResult JSON.' },
    ],
    docsPath: '/docs/cli-reference/',
    nativeTabNote: 'Eval trends and cross-run comparisons are also visible in the Registry tab → asset detail → "Eval trend".',
  },
  {
    id: 'nova-eval-list',
    name: 'nova eval list',
    journey: 'govern',
    description: 'List all registered eval suite adapters — shows suite ID, version, OCI digest, and entry point for every adapter in the novafabric.eval_suites group.',
    fields: [],
    docsPath: '/docs/cli-reference/',
    nativeTabNote: 'Registered eval suites are also listed in the Governance tab.',
  },
  {
    id: 'nova-eval-agent',
    name: 'nova eval agent',
    journey: 'govern',
    description: 'Run the eval suites of an asset through the legacy v0.1 interface. Prefer "nova eval run" for new work.',
    fields: [
      { key: 'asset-ref', label: 'asset@version', type: 'text', required: true, positional: true, hint: 'Asset name and version (e.g. summarizer-v2@0.4.1).' },
    ],
    docsPath: '/docs/cli-reference/',
  },

  // ── Govern: Risk Classification (v0.16 — ADR-0056) ────────────────────
  {
    id: 'nova-classify-run',
    name: 'nova classify run',
    journey: 'govern',
    description: 'Classify an AI system risk tier against EU AI Act, NIST AI RMF and OMB M-24-10, from a YAML system description or from flags.',
    fields: [
      { key: 'input', label: '--input', type: 'text', hint: 'Path to the AI system YAML description file. Without it, --name, --domain and --context are required.' },
    ],
    docsPath: '/docs/cli-reference/',
    nativeTabNote: 'Risk classification is also available from the Governance tab.',
  },
  {
    id: 'nova-classify-from-capsule',
    name: 'nova classify from-capsule',
    journey: 'govern',
    description: 'Classify an AI system\'s risk tier from the asset block of a capsule\'s capsule.yaml. "nova capture" does not write that block; without its domain and description the command exits 2.',
    fields: [
      { key: 'capsule-id', label: 'capsule', type: 'text', required: true, positional: true, hint: 'Run ID or path of the capsule directory.' },
    ],
    docsPath: '/docs/cli-reference/',
    nativeTabNote: 'Classification from capsule is also available from the Governance tab.',
  },
  {
    id: 'nova-classify-list-vocabularies',
    name: 'nova classify list-vocabularies',
    journey: 'govern',
    description: 'List all available classification vocabularies (EU AI Act, NIST AI RMF, OMB M-24-10).',
    fields: [],
    docsPath: '/docs/cli-reference/',
    nativeTabNote: 'Vocabularies are also listed in the Governance tab.',
  },

  // ── Audit & Verify ────────────────────────────────────────────────────
  {
    id: 'nova-scan-secrets',
    name: 'nova scan-secrets',
    journey: 'audit',
    description: 'Show the findings in a capsule\'s redaction log (redaction-proof.json). It reads that file only and does not scan the capsule again; use "nova redact" for that.',
    fields: [
      { key: 'capsule-dir', label: 'capsule-dir', type: 'text', required: true, positional: true, hint: 'Capsule directory or replay result directory.' },
      { key: 'fail-on', label: '--fail-on', type: 'select', options: ['critical', 'high', 'medium', 'low', 'info'], hint: 'Exit 2 if any finding at or above this severity is found (exit 1: missing or unreadable redaction proof). Useful for blocking CI pipelines.' },
    ],
    docsPath: '/docs/cli-reference/',
    nativeTabNote: 'Secret scan findings are also visible in the Runs tab → run detail → "secrets" view.',
  },
  {
    id: 'nova-redact',
    name: 'nova redact',
    journey: 'audit',
    description: 'Scan a capsule again for credentials, redact them and rewrite redaction-proof.json. A sealed capsule is refused unless --force-unseal and --rationale are given.',
    fields: [
      { key: 'capsule-dir', label: 'capsule-dir', type: 'text', required: true, positional: true, hint: 'Capsule directory.' },
    ],
    docsPath: '/docs/cli-reference/',
    nativeTabNote: 'Redaction is also available from the Runs tab → run detail → "Redact" button.',
  },
  {
    id: 'nova-export-evidence',
    name: 'nova export-evidence',
    journey: 'audit',
    description: 'Build a tamper-evident, ed25519-signed Evidence Bundle ZIP from a Run Capsule. The bundle includes a DSSE statement and can be verified offline.',
    fields: [
      { key: 'capsule-dir', label: 'capsule-dir', type: 'text', required: true, positional: true, hint: 'Capsule directory.' },
      { key: 'output', label: '--output', type: 'text', required: true, hint: 'Path of the ZIP to write.' },
      { key: 'key', label: '--key', type: 'text', required: true, hint: 'Ed25519 private key PEM to sign with. Required: the CLI creates no key. "nova init" writes ~/.novafabric/keys/signing_key.pem.' },
    ],
    docsPath: '/docs/cli-reference/',
    nativeTabNote: 'Evidence bundles can also be exported from the Runs tab → run detail → "Export evidence".',
  },
  {
    id: 'nova-lineage-provenance',
    name: 'nova lineage provenance',
    journey: 'audit',
    description: 'Walk the provenance chain (ancestors) of a node — shows every upstream asset, capsule, or run that contributed to producing the given ref.',
    fields: [
      { key: 'ref', label: 'ref', type: 'text', required: true, positional: true, hint: 'Node reference: asset name@version, run_id, or any lineage node ID.' },
      { key: 'depth', label: '--depth', type: 'number', defaultValue: '5', hint: 'Maximum hops to traverse upstream. Default: 5.' },
    ],
    docsPath: '/docs/cli-reference/',
    nativeTabNote: 'Provenance queries are also available in the Lineage tab → "Query Provenance" panel.',
  },
  {
    id: 'nova-lineage-blast-radius',
    name: 'nova lineage blast-radius',
    journey: 'audit',
    description: 'Walk the blast radius (descendants) of a node — shows every downstream asset or run that depends on the given ref. Essential for impact analysis.',
    fields: [
      { key: 'ref', label: 'ref', type: 'text', required: true, positional: true, hint: 'Node reference to fan out from (e.g. summarizer-v2@0.4.1).' },
      { key: 'depth', label: '--depth', type: 'number', defaultValue: '5', hint: 'Maximum hops to traverse downstream. Default: 5.' },
    ],
    docsPath: '/docs/cli-reference/',
    nativeTabNote: 'Blast-radius queries are also available in the Lineage tab → "Query Blast Radius" panel.',
  },
  {
    id: 'nova-lineage-replay-chain',
    name: 'nova lineage replay-chain',
    journey: 'audit',
    description: 'Query the replay chain for a run — shows the sequence of replays derived from an original capsule, including mode and outcome of each replay.',
    fields: [
      { key: 'run-id', label: 'run-id', type: 'text', required: true, positional: true, hint: 'The original run_id whose replay chain you want to trace.' },
    ],
    docsPath: '/docs/cli-reference/',
    nativeTabNote: 'Replay chains are also queryable in the Lineage tab → "Query Replay Chain" panel.',
  },
  {
    id: 'nova-lineage-time-travel',
    name: 'nova lineage time-travel',
    journey: 'audit',
    description: 'Show the lineage edges of a node as they existed at a past UTC time, given with --asof (ADR-0047).',
    fields: [
      { key: 'ref', label: 'ref', type: 'text', required: true, positional: true, hint: 'Node reference to query provenance for.' },
    ],
    docsPath: '/docs/cli-reference/',
  },
  {
    id: 'nova-lineage-emit-openlineage',
    name: 'nova lineage emit-openlineage',
    journey: 'audit',
    description: 'Emit OpenLineage run events for one capsule, or for every capsule in a directory, to stdout, a file or an HTTP endpoint (--output).',
    fields: [
      { key: 'path', label: 'path', type: 'text', required: true, positional: true, hint: 'Capsule directory, or a directory of capsules.' },
    ],
    docsPath: '/docs/cli-reference/',
  },
  {
    id: 'nova-hold-create',
    name: 'nova hold create',
    journey: 'audit',
    description: 'Place a legal hold on a registry: capsules cannot be deleted until it is released (ADR-0031).',
    fields: [
      { key: 'registry', label: 'registry', type: 'text', required: true, positional: true, hint: 'Registry identifier to hold.' },
      { key: 'reason', label: '--reason', type: 'text', required: true, hint: 'Human-readable hold reason (e.g. "Litigation hold — case #2026-047").' },
    ],
    docsPath: '/docs/cli-reference/',
    nativeTabNote: 'Holds can also be created and released from the Holds tab.',
  },
  {
    id: 'nova-policy-test',
    name: 'nova policy test',
    journey: 'audit',
    description: 'Run the Rego tests of a policy bundle. Needs `opa` on PATH.',
    fields: [],
    docsPath: '/docs/cli-reference/',
    nativeTabNote: 'Policy rules can also be tested interactively in the Policy tab.',
  },
  {
    id: 'nova-policy-explain',
    name: 'nova policy explain',
    journey: 'audit',
    description: 'Show the full record of one past policy decision from the audit log.',
    fields: [
      { key: 'decision-id', label: 'decision-id', type: 'text', required: true, positional: true, hint: 'ID of the decision in the audit log.' },
    ],
    docsPath: '/docs/cli-reference/',
  },
  {
    id: 'nova-policy-list',
    name: 'nova policy list',
    journey: 'audit',
    description: 'List Rego policy files and signed promotion policies — shows the active policy bundle contents and every signed policy version in the PolicyStore.',
    fields: [
      { key: 'namespace', label: '--namespace', type: 'text', hint: 'Filter signed policies to this namespace. Omit to list all namespaces.' },
      { key: 'bundle', label: '--bundle', type: 'text', hint: 'Rego bundle directory. Defaults to the built-in bundle.' },
    ],
    docsPath: '/docs/cli-reference/',
    nativeTabNote: 'The policy inventory is also visible in the Policy tab → "Policy Inventory" panel.',
  },
  {
    id: 'nova-policy-sign',
    name: 'nova policy sign',
    journey: 'audit',
    description: 'Create and sign a promotion policy that says who may propose and who may approve (ADR-0059). It is stored in the policy store and used by "nova seal propose".',
    fields: [
      { key: 'key', label: '--key', type: 'text', required: true, hint: 'Path to the signing key PEM (ECDSA P-256).' },
      { key: 'cert', label: '--cert', type: 'text', required: true, hint: 'Path to the X.509 certificate PEM.' },
    ],
    docsPath: '/docs/cli-reference/',
    nativeTabNote: 'Policy signing is also available from the Policy tab → "Sign Promotion Policy" panel; the active signed policy is shown in the Seal tab → "Promotion Policy" panel.',
  },
  {
    id: 'nova-lineage-import',
    name: 'nova lineage import',
    journey: 'audit',
    description: 'Index the lineage edges of one capsule, or of every capsule in a directory, into the lineage store. It reads lineage.jsonl from capsule directories, not Parquet or dbt files.',
    fields: [
      { key: 'path', label: 'path', type: 'text', required: true, positional: true, hint: 'Capsule directory, or a directory of capsules.' },
    ],
    docsPath: '/docs/cli-reference/',
  },
  {
    id: 'nova-seal-bypass',
    name: 'nova seal bypass',
    journey: 'audit',
    description: 'Create a time-limited bypass of the maker-checker SoD requirement (ADR-0059). Maximum 7 days (168 hours), or less if the promotion policy says so. It is signed and recorded in the hash-chained audit log. Needs --reason with at least 50 characters, a key and a certificate.',
    fields: [
      { key: 'capsule-id', label: 'capsule-id', type: 'text', required: true, positional: true, hint: 'The run_id of the capsule to bypass SoD for.' },
      { key: 'duration', label: '--duration', type: 'text', defaultValue: '24h', hint: 'Bypass window (e.g. 24h, 48h). Maximum: 168h (7 days).' },
      { key: 'key', label: '--key', type: 'text', required: true, hint: 'Path to the ECDSA P-256 private key PEM.' },
    ],
    docsPath: '/docs/cli-reference/',
  },
  {
    id: 'nova-seal-log-verify',
    name: 'nova seal log verify',
    journey: 'audit',
    description: 'Verify that the Merkle log is internally consistent. With --consistency and --old-root, also that it only grew since a tree head you kept (ADR-0041).',
    fields: [],
    docsPath: '/docs/cli-reference/',
    nativeTabNote: 'Log integrity is verifiable from the Seal tab → "Merkle Log Verify" panel.',
  },
  // ── Compliance audit (v0.16 — ADR-0061) ───────────────────────────────
  {
    id: 'nova-audit-map',
    name: 'nova audit map',
    journey: 'audit',
    description: 'Map the evidence of the captured capsules to the controls of a compliance profile and report the gaps. Exits 1 if a required control has no evidence.',
    fields: [
      { key: 'profile', label: '--profile', type: 'select', options: ['nist-ai-rmf', 'eu-ai-act-high-risk', 'gdpr', 'soc2-type2', 'iso42001', 'scientific-reproducibility'], defaultValue: 'nist-ai-rmf', hint: 'Compliance profile to map against.' },
    ],
    docsPath: '/docs/cli-reference/',
    nativeTabNote: 'Audit checkers are shown in the Compliance tab → "Compliance Audit" panel.',
  },
  {
    id: 'nova-audit-report',
    name: 'nova audit report',
    journey: 'audit',
    description: 'Write a compliance report over all captured capsules, or those under --data-dir, for one profile.',
    fields: [
      { key: 'profile', label: '--profile', type: 'select', options: ['nist-ai-rmf', 'eu-ai-act-high-risk', 'gdpr', 'soc2-type2', 'iso42001', 'scientific-reproducibility'], defaultValue: 'nist-ai-rmf', hint: 'Compliance profile to audit against.' },
      { key: 'format', label: '--format', type: 'select', options: ['json-ld', 'text'], defaultValue: 'json-ld', hint: 'Output format.' },
    ],
    docsPath: '/docs/cli-reference/',
    nativeTabNote: 'Compliance audit is also available from the Compliance tab → "Compliance Audit" panel.',
  },
  {
    id: 'nova-audit-verify',
    name: 'nova audit verify',
    journey: 'audit',
    description: 'Check that an audit report file is well-formed. The report is not signed, and its scores are not computed again: use "nova audit map" for that.',
    fields: [
      { key: 'report-path', label: 'report.json', type: 'text', required: true, positional: true, hint: 'Path to a report written by "nova audit report".' },
    ],
    docsPath: '/docs/cli-reference/',
  },
  {
    id: 'nova-audit-bundle',
    name: 'nova audit bundle',
    journey: 'audit',
    description: 'Export a ZIP with the audit report and the contributing capsule files for a compliance profile. The ZIP is not signed and is not a compliance verdict.',
    fields: [
      { key: 'profile', label: '--profile', type: 'select', options: ['nist-ai-rmf', 'eu-ai-act-high-risk', 'gdpr', 'soc2-type2', 'iso42001', 'scientific-reproducibility'], defaultValue: 'nist-ai-rmf', hint: 'Compliance profile to bundle.' },
      { key: 'output', label: '--output', type: 'text', hint: 'Output path for the audit bundle ZIP.' },
    ],
    docsPath: '/docs/cli-reference/',
  },
  {
    id: 'nova-audit-coverage',
    name: 'nova audit coverage',
    journey: 'audit',
    description: 'Show the control coverage of all captured capsules, or those under --data-dir, for one profile. Exits 1 below --threshold.',
    fields: [],
    docsPath: '/docs/cli-reference/',
  },
  // ── Examiner exports (v0.16 — ADR-0061/0062) ──────────────────────────
  {
    id: 'nova-export-examiner-bagit',
    name: 'nova export-examiner bagit',
    journey: 'audit',
    description: 'Export a capsule as an RFC 8493 BagIt archive — suitable for digital preservation repositories (DSpace, Archivematica).',
    fields: [
      { key: 'capsule-id', label: 'capsule-id', type: 'text', required: true, positional: true, hint: 'The run_id of the capsule. Its directory goes into --data-dir.' },
    ],
    docsPath: '/docs/cli-reference/',
    nativeTabNote: 'BagIt export is also available from the Compliance tab → "Examiner Export" panel.',
  },
  {
    id: 'nova-export-examiner-pccp',
    name: 'nova export-examiner pccp',
    journey: 'audit',
    description: 'Export an FDA Predetermined Change Control Plan (PCCP) package as JSON, comparing a --baseline and a --proposed capsule — for AI/ML-based SaMD.',
    fields: [
      { key: 'output', label: '--output', type: 'text', required: true, hint: 'Output path for the PCCP JSON file.' },
    ],
    docsPath: '/docs/cli-reference/',
    nativeTabNote: 'PCCP export is also available from the Compliance tab → "Examiner Export" panel.',
  },
  {
    id: 'nova-export-examiner-iso42001',
    name: 'nova export-examiner iso42001',
    journey: 'audit',
    description: 'Export an ISO/IEC 42001:2023 evidence package for an audit --period, from the capsules in --data-dir.',
    fields: [
      { key: 'output', label: '--output', type: 'text', required: true, hint: 'Output path for the ISO 42001 package ZIP.' },
    ],
    docsPath: '/docs/cli-reference/',
    nativeTabNote: 'ISO 42001 export is also available from the Compliance tab → "Examiner Export" panel.',
  },
  {
    id: 'nova-export-annex-iv',
    name: 'nova export-annex-iv',
    journey: 'audit',
    description: 'Generate EU AI Act Annex IV technical documentation as JSON-LD: NovaFabric\'s own checklist of 15 elements for the 9 points of Annex IV.',
    fields: [
      { key: 'capsule-dir', label: 'capsule-dir', type: 'text', required: true, positional: true, hint: 'Capsule directory.' },
      { key: 'output-dir', label: '--output-dir', type: 'text', required: true, hint: 'Output directory for Annex IV documentation.' },
      { key: 'deployment-id', label: '--deployment-id', type: 'text', required: true, hint: 'Deployment identifier for the AI system.' },
      { key: 'pdf', label: '--pdf', type: 'toggle', hint: 'Also generate a PDF version of the Annex IV document.' },
    ],
    docsPath: '/docs/cli-reference/',
    nativeTabNote: 'EU AI Act Annex IV export is also available from the Compliance tab.',
  },
  {
    id: 'nova-export-nis2',
    name: 'nova export-nis2',
    journey: 'audit',
    description: 'Generate a NIS2 incident report per Directive (EU) 2022/2555 Art. 23 — Phase 1 ≤24h, Phase 2 ≤72h, Phase 3 ≤1 month.',
    fields: [
      { key: 'capsule-dir', label: 'capsule-dir', type: 'text', required: true, positional: true, hint: 'Capsule directory.' },
      { key: 'output', label: '--output', type: 'text', required: true, hint: 'Output path for the NIS2 report.' },
      { key: 'incident-id', label: '--incident-id', type: 'text', required: true, hint: 'Incident identifier for cross-reference.' },
      { key: 'phase', label: '--phase', type: 'select', options: ['1', '2', '3'], defaultValue: '1', hint: 'NIS2 notification phase.' },
    ],
    docsPath: '/docs/cli-reference/',
    nativeTabNote: 'NIS2 report export is also available from the Compliance tab.',
  },
  {
    id: 'nova-subject-proof',
    name: 'nova subject-proof',
    journey: 'audit',
    description: 'Report the redaction records indexed for a data subject (GDPR Art. 17 evidence). It reads the local redaction index and does not check the capsules again. Needs NOVA_PII_PEPPER.',
    fields: [
      { key: 'subject-id', label: 'subject-id', type: 'text', required: true, positional: true, hint: 'Data subject identifier (e.g. user@example.com). Never stored — only an HMAC is queried.' },
      { key: 'output', label: '--output', type: 'text', hint: 'Output path for the report JSON. Defaults to stdout.' },
    ],
    docsPath: '/docs/cli-reference/',
    nativeTabNote: 'GDPR subject proof is also available from the Compliance tab.',
  },
  {
    id: 'nova-aibom-generate',
    name: 'nova aibom generate',
    journey: 'audit',
    description: 'Generate CycloneDX 1.7 AI-BOMs for one or all capsules — per-deployment input to EU CRA SBOM work, not a compliance verdict. Skips capsules that already have an aibom.json unless --force.',
    fields: [
      { key: 'capsule-dir', label: 'capsule-dir', type: 'text', positional: true, hint: 'A single capsule directory to generate an AIBOM for. Omit and use --all to batch-process every capsule.' },
      { key: 'all', label: '--all', type: 'toggle', hint: 'Generate aibom.json for every capsule under --capsules-dir that does not already have one.' },
      { key: 'capsules-dir', label: '--capsules-dir', type: 'text',
        visibleWhen: { field: 'all', value: 'true' },
        hint: 'Directory of capsules for --all. Default: $NOVAFABRIC_CAPSULE_DIR or $NOVAFABRIC_HOME/capsules.' },
      { key: 'force', label: '--force', type: 'toggle', hint: 'Regenerate aibom.json even if one already exists.' },
    ],
    docsPath: '/docs/cli-reference/',
    nativeTabNote: 'AI-SBOM generation is also available from the Compliance tab → "Generate AI-SBOM" panel.',
  },
  {
    id: 'nova-run-lineage',
    name: 'nova run lineage',
    journey: 'audit',
    description: 'Show the lineage edges of a distributed run, read from the spool directory.',
    fields: [
      { key: 'run-id', label: 'run-id', type: 'text', required: true, positional: true, hint: 'The run_id whose lineage edges to show.' },
      { key: 'edge-types', label: '--edge-types', type: 'text', hint: 'Comma-separated edge type filter (e.g. spawned,delegated_to).' },
    ],
    docsPath: '/docs/cli-reference/',
    nativeTabNote: 'Run lineage edges are also available from the Runs tab → run detail, or in the Lineage tab → enter a run_id in any query panel.',
  },

  // ── Infrastructure ────────────────────────────────────────────────────
  {
    id: 'nova-api-proxy',
    name: 'nova api-proxy',
    journey: 'infra',
    description: 'Start a local HTTP proxy that forwards LLM API calls to an upstream provider and records them in the active Run Capsule.',
    fields: [
      { key: 'upstream-url', label: '--upstream-url', type: 'text', required: true, hint: 'The upstream LLM API base URL (e.g. https://api.openai.com).' },
    ],
    docsPath: '/docs/cli-reference/',
  },
  {
    id: 'nova-mcp-proxy',
    name: 'nova mcp-proxy',
    journey: 'infra',
    description: 'Record the tool exchanges with an MCP server in the active Run Capsule. By default it starts the server and talks over stdio; with --listen and --upstream-url it forwards HTTP.',
    fields: [
      { key: 'command', label: 'command', type: 'text', positional: true, hint: 'Command that starts the upstream MCP server. Omit it in HTTP mode.' },
    ],
    docsPath: '/docs/cli-reference/',
  },
  {
    id: 'nova-doctor',
    name: 'nova doctor',
    journey: 'infra',
    description: 'Run diagnostic checks on the installation: directories, keys, database, schema version and storage backend.',
    fields: [
      { key: 'check-storage', label: '--check-storage', type: 'toggle', hint: 'Also report the metadata store: backend, schema version, migration status and row counts. Read-only.' },
    ],
    docsPath: '/docs/cli-reference/',
  },
  {
    id: 'nova-serve',
    name: 'nova serve',
    journey: 'infra',
    description: 'Start the local dashboard server (this UI). Requires novafabric[serve] extras. The token printed on startup must be entered in the Connect panel.',
    fields: [
      { key: 'port', label: '--port', type: 'number', defaultValue: '4321', hint: 'Port to bind. Default: 4321.' },
      { key: 'host', label: '--host', type: 'text', defaultValue: '127.0.0.1', hint: 'Interface to bind. Another address than loopback also needs --insecure.' },
      { key: 'db-path', label: '--db-path', type: 'text', hint: 'Path to the registry SQLite file. Default: ~/.novafabric/registry.db.' },
      { key: 'capsule-dir', label: '--capsule-dir', type: 'text', hint: 'Directory containing Run Capsule subdirectories. Default: where "nova capture" writes.' },
      { key: 'experimental', label: '--experimental', type: 'toggle', defaultValue: 'true', hint: 'Required flag — acknowledges the dashboard is experimental.' },
    ],
    docsPath: '/docs/cli-reference/',
  },
  {
    id: 'nova-new-run-id',
    name: 'nova new-run-id',
    journey: 'infra',
    description: 'Print a fresh ULID for use as NOVAFABRIC_GLOBAL_RUN_ID. nova capture puts that ID on its --emit-spool events, not in the capsule.',
    fields: [],
    docsPath: '/docs/cli-reference/',
  },
  {
    id: 'nova-capsule-delete',
    name: 'nova capsule delete',
    journey: 'infra',
    description: 'Delete a Run Capsule from disk and its lineage entries from the store. Refused while any legal hold is active, a WORM lock or NovaSeal seal protects it, a retention policy prohibits deletion or cannot be read, or it is inside the longest retention window of any registry.',
    fields: [
      { key: 'capsule-id', label: 'capsule-id', type: 'text', required: true, positional: true, hint: 'The run_id of the capsule to delete.' },
      { key: 'force', label: '--force', type: 'toggle', hint: 'Skip the retention-window check only. Holds, WORM locks and seals still refuse. Deletion is irreversible.' },
    ],
    docsPath: '/docs/cli-reference/',
  },
  {
    id: 'nova-db-migrate',
    name: 'nova db migrate-to-postgres',
    journey: 'infra',
    description: 'Copy the SQLite metadata store (--source) to Postgres (--target) for server mode (ADR-0050). The source is not changed, and running it again is safe. Requires novafabric[server].',
    fields: [],
    docsPath: '/docs/cli-reference/',
  },
  {
    id: 'nova-login',
    name: 'nova login',
    journey: 'infra',
    description: "Log in through a server's DEMO device grant (testing only: needs NOVAFABRIC_SERVER_DEMO_DEVICE_GRANT=1 on the server; the API does not accept the token). Real servers: IdP bearer token, API key or `nova server issue-token`.",
    fields: [
      { key: 'server', label: '--server', type: 'text', defaultValue: 'http://localhost:7433', hint: 'URL of the NovaFabric server (e.g. http://localhost:7433).' },
    ],
    docsPath: '/docs/cli-reference/',
  },
  {
    id: 'nova-logout',
    name: 'nova logout',
    journey: 'infra',
    description: 'Remove the stored credentials for a NovaFabric server, or for all of them without --server.',
    fields: [],
    docsPath: '/docs/cli-reference/',
  },
  {
    id: 'nova-migrate',
    name: 'nova migrate',
    journey: 'infra',
    description: 'Copy a schema_version 0.1.0 capsule to --output in the 1.0.0 format. The source is not changed, and its seal does not cover the copy.',
    fields: [
      { key: 'source', label: 'source', type: 'text', required: true, positional: true, hint: 'Capsule directory to convert.' },
    ],
    docsPath: '/docs/cli-reference/',
  },
  {
    id: 'nova-rebuild-metadata-db',
    name: 'nova rebuild-metadata-db',
    journey: 'infra',
    description: 'Disaster recovery: rebuild the metadata database from the WORM object store\'s manifest chain log (checkpoint + delta replay). The in-memory `local` backend is refused — rebuild from the store that holds the chain log.',
    fields: [
      // Empty, not the CLI's `local` default, which the command refuses. `azure_blob` and `gcs`
      // have no bucket setting yet, so neither can run.
      { key: 'backend', label: '--backend', type: 'select', options: ['', 's3', 'minio', 'ceph_rgw'], defaultValue: '', hint: 'WORM backend holding the chain log (env NOVA_OCS_BACKEND). `local` is an in-memory test adapter and exits 2.' },
      { key: 'prefix', label: '--prefix', type: 'text', hint: 'Tenant or tenant/run_id prefix to scan (empty = all tenants).' },
      { key: 'target-db', label: '--target-db', type: 'text', hint: 'Output SQLite database. Default: nova-metadata-rebuild.db.' },
    ],
    docsPath: '/docs/cli-reference/',
  },
  {
    id: 'nova-ingest-capsule',
    name: 'nova ingest-capsule',
    journey: 'infra',
    description: 'Index a capsule from disk into the runs metadata store — pass a run_id for a single capsule or --all to re-index every capsule in the capsule directory.',
    fields: [
      { key: 'run-id', label: 'run-id', type: 'text', positional: true, hint: 'Run ID to ingest. Omit when using --all.' },
      { key: 'all', label: '--all', type: 'toggle', hint: 'Re-index all capsules in the capsule directory.' },
      { key: 'capsule-dir', label: '--capsule-dir', type: 'text', hint: 'Override NOVAFABRIC_CAPSULE_DIR.' },
      { key: 'db-path', label: '--db-path', type: 'text', hint: 'Override NOVAFABRIC_DB_PATH.' },
    ],
    docsPath: '/docs/cli-reference/',
    nativeTabNote: 'Capsule reindexing is also available from the Admin tab → "Reindex Capsules" panel.',
  },
  {
    id: 'nova-server-start',
    name: 'nova server start',
    journey: 'infra',
    description: 'Start the multi-user REST API server (ADR-0027). Requires novafabric[server]. The Postgres backend reads NOVAFABRIC_POSTGRES_DSN; without OIDC the server prints a local bearer token. For the dashboard use "nova serve".',
    fields: [
      { key: 'host', label: '--host', type: 'text', defaultValue: '127.0.0.1', hint: 'Interface to bind. Use 0.0.0.0 for LAN/container access.' },
      { key: 'port', label: '--port', type: 'number', defaultValue: '7433', hint: 'Port to bind. Default: 7433, or the port in the config.' },
    ],
    docsPath: '/docs/cli-reference/',
    nativeTabNote: 'You can also start the combined dashboard+server with "nova serve --experimental".',
  },
  {
    id: 'nova-server-flush-jwks-cache',
    name: 'nova server flush-jwks-cache',
    journey: 'infra',
    description: 'Force the running NovaFabric server to re-fetch its JWKS from the OIDC provider. Use after rotating OIDC signing keys or when auth failures suggest a stale key cache.',
    fields: [],
    docsPath: '/docs/cli-reference/',
    nativeTabNote: 'JWKS cache flush is also available from the Admin tab → "OIDC Configuration" section.',
  },
  {
    id: 'nova-lineage-store-migrate',
    name: 'nova lineage-store migrate',
    journey: 'infra',
    description: 'Copy lineage edges from a Parquet file into a SQLite lineage store, the only target. It only reports what it would do unless --commit is given.',
    fields: [
      { key: 'parquet', label: 'edges.parquet', type: 'text', positional: true, hint: 'Path to the source Parquet file.' },
    ],
    docsPath: '/docs/cli-reference/',
  },
  {
    id: 'nova-lineage-store-profile',
    name: 'nova lineage-store profile',
    journey: 'infra',
    description: 'Print a ready-to-use docker-compose deployment profile for a lineage store backend — KuzuDB vertical single-node or JanusGraph + Cassandra minimal cluster.',
    fields: [
      { key: 'target', label: '--target', type: 'select', options: ['kuzudb-vertical', 'janusgraph-minimal'], defaultValue: 'kuzudb-vertical', hint: 'Profile target backend.' },
      { key: 'node-size', label: '--node-size', type: 'text', defaultValue: '16g-ram-500g-nvme', hint: 'Node size tag for kuzudb-vertical.',
        visibleWhen: { field: 'target', value: 'kuzudb-vertical' } },
      { key: 'rf', label: '--rf', type: 'number', defaultValue: '3', hint: 'Cassandra replication factor for janusgraph-minimal. Use 1 for dev.',
        visibleWhen: { field: 'target', value: 'janusgraph-minimal' } },
      { key: 'image-tag', label: '--image-tag', type: 'text', defaultValue: '', hint: 'Deprecated: overrides all janusgraph-minimal images (janusgraph/cassandra/novafabric) to one tag. Leave blank to use each image\'s own pinned default.' },
    ],
    docsPath: '/docs/cli-reference/',
    nativeTabNote: 'Deployment profiles are also available from the Infra tab → "Lineage Store Deployment Profile" panel.',
  },
  {
    id: 'nova-asset-diff',
    name: 'nova asset diff',
    journey: 'infra',
    description: 'Diff two asset spec versions — compares schema, metadata fields, and capability declarations. This is a spec/definition diff, not a Run Capsule diff.',
    fields: [
      { key: 'ref-a', label: 'asset@version-a', type: 'text', required: true, positional: true, hint: 'First asset version (e.g. summarizer-v2@0.3.0).' },
      { key: 'ref-b', label: 'asset@version-b', type: 'text', required: true, positional: true, hint: 'Second asset version (e.g. summarizer-v2@0.4.1).' },
    ],
    docsPath: '/docs/cli-reference/',
    nativeTabNote: 'Run Capsule diffs are in the Diff tab. This command diffs asset spec definitions, not run outputs.',
  },
  {
    id: 'nova-db-upgrade',
    name: 'nova db upgrade',
    journey: 'infra',
    description: 'Run Alembic schema migrations against the configured database. Upgrades to HEAD by default; pass --revision to upgrade to a specific migration target.',
    fields: [
      { key: 'revision', label: '--revision', type: 'text', defaultValue: 'head', hint: 'Alembic revision target. Default: head (latest). Use a specific hash to upgrade to a named migration.' },
    ],
    docsPath: '/docs/cli-reference/',
  },
];

export const JOURNEY_LABELS: Record<Journey, string> = {
  debug: 'Debug & Investigate',
  govern: 'Govern & Promote',
  audit: 'Audit & Verify',
  infra: 'Infrastructure',
};

// ── Full CLI coverage ──────────────────────────────────────────────────────
// GENERATED_COMMANDS is auto-derived from the live Typer app by
// `ui/dashboard/scripts/gen-command-registry.py` and covers every `nova` command. The
// hand-curated defs above provide richer copy (hints, native-tab notes) for the
// most-used commands and WIN on collision. Every other command still appears in
// the CommandsTab as a generated form, so the dashboard mirrors the full CLI.
//
// To refresh after adding/removing a CLI command:
//   uv run python ui/dashboard/scripts/gen-command-registry.py
// A pytest guard (tests/serve/test_command_registry_coverage.py) fails CI if
// any CLI command is missing from this registry, or if a hand-curated def above names an
// option, argument or choice that its command does not have.

const _generatedByName = new Map(GENERATED_COMMANDS.map((c) => [c.name, c]));
const _curatedNames = new Set(CURATED_COMMANDS.map((c) => c.name));

const _flagOf = (f: CommandField): string => f.flag ?? `--${f.key}`;

/**
 * A curated def's copy (labels, hints, options, sections) on the real CLI's flags.
 *
 * The generated def is derived from the Typer app, so it is the authority on which
 * options exist; a curated flag the CLI lacks (`nova capture --scenario`, `nova verify
 * --verbose`, …) is dropped, and a real flag the curated list forgot is appended. Review
 * frontend-dashboard-09: curated defs used to replace the generated ones outright, so a
 * copied command failed with "No such option".
 */
export function reconcileWithGenerated(curated: CommandDef, generated: CommandDef | undefined): CommandDef {
  if (!generated) return curated;
  const real = new Map(generated.fields.filter((f) => !f.positional).map((f) => [_flagOf(f), f]));
  const hasRunnerOption = real.has('--runner-option');
  const used = new Set<string>();
  const fields: CommandField[] = [];
  // Positionals are the CLI's: a curated one only relabels the argument at the same
  // position. One the CLI lacks would be an "unexpected extra argument".
  const positionals = generated.fields.filter((f) => f.positional);
  let nth = 0;
  for (const cf of curated.fields) {
    if (cf.positional) {
      const arg = positionals[nth++];
      if (arg) fields.push({ ...cf, argv: arg.argv } as CommandField);
    } else if (cf.runnerOption) {
      if (hasRunnerOption) fields.push(cf);
    } else if (real.has(_flagOf(cf))) {
      used.add(_flagOf(cf));
      fields.push({ ...real.get(_flagOf(cf))!, ...cf, flag: _flagOf(cf) } as CommandField);
    }
  }
  const relabelled = new Set(positionals.slice(0, nth));
  for (const gf of generated.fields) {
    if (gf.positional ? relabelled.has(gf) : used.has(_flagOf(gf)) || (hasRunnerOption && _flagOf(gf) === '--runner-option')) continue;
    fields.push(gf);
  }
  return { ...curated, fields };
}

/**
 * The complete command set shown in the dashboard: every hand-curated def, plus
 * a generated def for each remaining `nova` command not covered by a curated one.
 */
export const COMMANDS: readonly CommandDef[] = [
  ...CURATED_COMMANDS.map((c) => reconcileWithGenerated(c, _generatedByName.get(c.name))),
  ...GENERATED_COMMANDS.filter((c) => !_curatedNames.has(c.name)),
];

/** The "family" of a command — its first token after `nova` (e.g. `seal`, `kg`),
 *  or the command name itself for top-level single commands. Used to sub-group
 *  the long command list in the sidebar. */
export function commandFamily(cmd: CommandDef): string {
  const parts = cmd.name.split(' '); // ['nova', 'seal', 'sign']
  return parts.length > 2 ? parts[1] : parts[1] ?? '';
}
