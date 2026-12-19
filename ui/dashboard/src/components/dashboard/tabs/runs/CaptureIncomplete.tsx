/**
 * "Capture incomplete" states for the Runs view (issues #273, #268).
 *
 * `nova capture` writes `capsule.yaml` once before finalization with
 * `metadata.capture_incomplete` and replaces it with the final manifest as its
 * last write. A capsule that still carries the key was left by a capture that
 * stopped part way (its process killed, or a write that failed, e.g. with the
 * disk full). The server flags such a run with `capture_incomplete: true` on
 * `GET /api/runs`, `/api/runs/search` and `/api/runs/{id}`; `nova validate` and
 * `nova verify` fail it.
 *
 * The manifest's recorded `status` (often `success`: it is the workload's exit
 * status) is kept and shown as recorded, but never on its own: wherever this
 * module is used, the run reads "Capture incomplete" in words, not by colour
 * alone, and no view presents it as a finished, verified run.
 */
import { useId } from 'react';
import type { FullCapsule, RunSummary } from '../../../../lib/api';
import CopyButton from '../../../ui/CopyButton';

export const CAPTURE_INCOMPLETE_LABEL = 'Capture incomplete';

/** The `metadata` key the in-progress manifest carries (`_capsule_incomplete.py`). */
const MARKER_KEY = 'capture_incomplete';

/**
 * True when the server flagged the run (`capture_incomplete: true` on the
 * summary or the detail) or the manifest it returned still carries
 * `metadata.capture_incomplete`. Anything else, including an older server that
 * sends neither, is false: this never guesses a run incomplete.
 */
export function isCaptureIncomplete(
  run?: Pick<RunSummary, 'capture_incomplete'> | null,
  capsule?: Pick<FullCapsule, 'capture_incomplete' | 'manifest'> | null,
): boolean {
  if (run?.capture_incomplete === true || capsule?.capture_incomplete === true) return true;
  const metadata = (capsule?.manifest as Record<string, unknown> | undefined)?.metadata;
  if (!metadata || typeof metadata !== 'object') return false;
  return Boolean((metadata as Record<string, unknown>)[MARKER_KEY]);
}

/** Characters a POSIX shell word can hold unquoted. */
const SHELL_SAFE = /^[A-Za-z0-9_@%+=:,./-]+$/;

/** `nova validate <dir>`, the directory quoted for a POSIX shell when it needs it. */
export function validateCommand(capsulePath: string): string {
  const dir = capsulePath || '<capsule_dir>';
  // A leading "~/" stays outside the quotes so that the shell expands it.
  const home = dir.startsWith('~/') ? '~/' : '';
  const rest = dir.slice(home.length);
  const word = dir === '<capsule_dir>' || SHELL_SAFE.test(rest) ? rest : `'${rest.replace(/'/g, `'\\''`)}'`;
  return `nova validate ${home}${word}`;
}

const BADGE_CLASS =
  'inline-flex items-center gap-1 shrink-0 px-1.5 py-px rounded text-2xs font-mono font-medium ' +
  'border border-[color-mix(in_oklab,var(--color-status-pending)_45%,transparent)] ' +
  'bg-[var(--color-pending-tint)] text-[var(--color-status-pending)]';

/**
 * The run list / header badge. Its visible text is the status; the recorded
 * status follows for screen readers, so "success" is never heard alone.
 */
export function CaptureIncompleteBadge({ recordedStatus }: { recordedStatus?: string | null }) {
  return (
    <span
      data-testid="capture-incomplete-badge"
      className={BADGE_CLASS}
      title={`The capture stopped before it finished writing this capsule; nova validate fails it.${
        recordedStatus ? ` Recorded status: ${recordedStatus}.` : ''
      }`}
    >
      <span aria-hidden="true">⚠</span>
      {CAPTURE_INCOMPLETE_LABEL}
      <span className="sr-only">
        {recordedStatus ? ` (recorded status: ${recordedStatus}; not a finished capture)` : ' (not a finished capture)'}
      </span>
    </span>
  );
}

/** The explanation at the top of an incomplete run's detail, with the CLI check. */
export function CaptureIncompleteNotice({
  capsulePath,
  recordedStatus,
}: {
  capsulePath: string;
  recordedStatus?: string | null;
}) {
  const command = validateCommand(capsulePath);
  const headingId = useId();
  return (
    <section
      aria-labelledby={headingId}
      data-testid="capture-incomplete-notice"
      className="mb-3 rounded-lg border border-[color-mix(in_oklab,var(--color-status-pending)_40%,transparent)] bg-[var(--color-pending-tint)] p-3 space-y-1.5 text-xs"
    >
      <h3 id={headingId} className="font-medium text-[var(--color-status-pending)]">
        <span aria-hidden="true">⚠ </span>
        {CAPTURE_INCOMPLETE_LABEL}: this capsule is not a complete record
      </h3>
      <p className="text-[var(--color-text)]">
        The capture stopped before it wrote the final manifest: <code className="font-mono">nova capture</code> was
        stopped, or a write failed (for example with the disk full). The manifest still carries{' '}
        <code className="font-mono">metadata.capture_incomplete</code>. What is shown here was recorded, but calls,
        files and digests from the end of the run may be missing.
        {recordedStatus ? (
          <>
            {' '}The recorded status <code className="font-mono">{recordedStatus}</code> is the workload&apos;s, not
            the outcome of a finished capture.
          </>
        ) : null}
      </p>
      <p className="text-[var(--color-text-muted)]">
        <code className="font-mono">nova validate</code> and <code className="font-mono">nova verify</code> fail this
        capsule. Check it from the command line:
      </p>
      <p className="flex items-start gap-2 min-w-0">
        <code
          data-testid="capture-incomplete-command"
          className="flex-1 min-w-0 break-all font-mono text-[10px] text-[var(--color-text)] bg-[var(--color-bg-sunken)] rounded px-1.5 py-1"
        >
          {command}
        </code>
        <CopyButton text={command} label="Copy" />
      </p>
    </section>
  );
}
