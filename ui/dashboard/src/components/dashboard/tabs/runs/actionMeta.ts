/**
 * ConfirmDialog copy (title / description / CLI equivalent / confirm label)
 * for each run action. Extracted verbatim from the former RunsTab monolith —
 * behavior frozen.
 */
import type { RunSummary } from '../../../../lib/api';
import { refusalStatus } from '../../../../lib/capabilityState';
import { FEATURE_CAPABILITY, type GatedFeature } from '../../../../lib/featureGate';
import { isReplayAction, replayActionErrorText } from './replayOutcome';
import type { RunAction } from './types';
import { REPLAY_BOUNDARIES, boundarySentence } from '../../../replay/boundary';
import { novaCommand, pathWord } from '../../../../lib/shell';
import { isRedactionRefusal } from '../../../../lib/redactionRefusal';

/**
 * The route capability and CLI equivalent behind each run action (#283): the
 * buttons are disabled with this reason and command when the server's
 * `/api/version` says the route is not served, and behave as before otherwise.
 */
export const RUN_ACTION_GATE: Readonly<Record<RunAction, GatedFeature>> = {
  export: FEATURE_CAPABILITY.runEvidenceExport,
  replay: FEATURE_CAPABILITY.runReplay,
  'dry-run': FEATURE_CAPABILITY.runDryRun,
  semantic: FEATURE_CAPABILITY.runSemantic,
  exact: FEATURE_CAPABILITY.runExact,
  redact: FEATURE_CAPABILITY.runRedact,
  delete: FEATURE_CAPABILITY.runDelete,
};

/**
 * Pure: the words for a run action the server did not carry out. A refusal
 * (401/403) is said as one and a route the server does not have (404/501) as
 * that, each with the CLI equivalent as the safe alternative; anything else is
 * a failure in the server's own words.
 */
export function runActionFailureText(action: RunAction, e: unknown, cli: string): string {
  const message = e instanceof Error ? e.message : String(e);
  const alternative = `CLI equivalent (on the server host): ${cli}`;
  if (action === 'export' && isRedactionRefusal(message)) {
    return `export refused: ${message}. The console cannot override this check. Review the capsule's redaction-proof.json first; to export it anyway, run on the server host: ${cli} --allow-unsafe-skips`;
  }
  const status = (e as { status?: unknown } | null)?.status;
  const refused = refusalStatus(e);
  if (refused === null && (status === 404 || status === 501)) {
    return `${action} is not available on this server (HTTP ${status}): ${message}. ${alternative}`;
  }
  const base = isReplayAction(action)
    ? replayActionErrorText(action, e)
    : refused !== null
    ? `${action} refused by the server (HTTP ${refused}): ${message}`
    : `${action} failed: ${message}`;
  return refused !== null ? `${base}. ${alternative}` : base;
}

export interface ActionMeta {
  title: string;
  description: string;
  cliEquivalent: string;
  confirmLabel: string;
}

export function buildActionMeta(actionTarget: { run: RunSummary; action: RunAction } | null): ActionMeta | null {
  if (!actionTarget) return null;
  const capsule = pathWord(actionTarget.run.capsule_path);
  return {
    title: actionTarget.action === 'export' ? 'Export signed evidence bundle'
         : actionTarget.action === 'replay' ? 'Run forensic replay'
         : actionTarget.action === 'dry-run' ? 'Dry-run policy check'
         : actionTarget.action === 'semantic' ? 'Semantic similarity analysis'
         : actionTarget.action === 'exact' ? 'Exact replay eligibility check'
         : actionTarget.action === 'delete' ? 'Delete capsule'
         : 'Re-scan & redact capsule',
    description: actionTarget.action === 'export'
      ? `Build a tamper-evident, ed25519-signed ZIP from this capsule. Output goes to ~/.novafabric/evidence/${actionTarget.run.run_id}.zip.`
      : actionTarget.action === 'replay'
      ? `Forensic mode: read-only inspection of what the capsule recorded. ${boundarySentence(REPLAY_BOUNDARIES.forensic)}`
      : actionTarget.action === 'dry-run'
      ? `Forensic dry run: lists the recorded tool calls, each marked MOCK because forensic mode runs no tool. It does not preview what a mocked replay would refuse; use nova replay --dry-run for that. ${boundarySentence(REPLAY_BOUNDARIES['dry-run'])}`
      : actionTarget.action === 'semantic'
      ? `Compute pairwise text similarity across model call responses in this capsule. Reports a similarity score (0–100%). Read-only. ${boundarySentence(REPLAY_BOUNDARIES.semantic)}`
      : actionTarget.action === 'exact'
      ? `Check the preconditions for an exact re-run: a command to re-run, a deterministic environment lock, a seed on every model call, no tool-schema drift and no unreadable records. Nothing is re-run. ${boundarySentence(REPLAY_BOUNDARIES.exact)}`
      : actionTarget.action === 'delete'
      ? `This permanently deletes capsule ${actionTarget.run.run_id} and cannot be undone. Refused while any legal hold is active, a WORM lock or NovaSeal seal protects it, a retention policy prohibits deletion or cannot be read, or it is inside a retention window.`
      : 'Re-run the secret scanner against this capsule and overwrite redaction-proof.json. Existing unsafe_skips are preserved.',
    cliEquivalent: actionTarget.action === 'export'
      ? novaCommand('nova export-evidence', {
          args: [capsule],
          options: [
            ['--output', pathWord(`~/.novafabric/evidence/${actionTarget.run.run_id}.zip`)],
            ['--key', pathWord('~/.novafabric/keys/signing_key.pem')],
          ],
        })
      : actionTarget.action === 'replay'
      ? novaCommand('nova replay', { args: [capsule], options: [['--mode', 'forensic']] })
      : actionTarget.action === 'dry-run'
      ? novaCommand('nova replay', { args: [capsule], options: [['--mode', 'forensic'], '--dry-run'] })
      : actionTarget.action === 'semantic'
      ? novaCommand('nova replay', { args: [capsule], options: [['--mode', 'semantic']] })
      : actionTarget.action === 'exact'
      ? novaCommand('nova replay', { args: [capsule], options: [['--mode', 'exact']] })
      : actionTarget.action === 'delete'
      ? novaCommand('nova capsule delete', { args: [actionTarget.run.run_id], options: [['--registry', 'default']] })
      : novaCommand('nova redact', { args: [capsule] }),
    confirmLabel: actionTarget.action === 'export' ? 'Export bundle'
                : actionTarget.action === 'replay' ? 'Run forensic replay'
                : actionTarget.action === 'dry-run' ? 'Run dry-run check'
                : actionTarget.action === 'semantic' ? 'Run semantic analysis'
                : actionTarget.action === 'exact' ? 'Run exact eligibility check'
                : actionTarget.action === 'delete' ? 'Delete capsule'
                : 'Re-scan & write proof',
  };
}
