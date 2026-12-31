/**
 * Trust Center — per-check verification list for one run (issue #271).
 *
 * Renders `buildTrustChecks` (see ./checks.ts): every check `nova verify`
 * performs, each with its status in words, the reason, what it looked at, and
 * the `nova verify` command an auditor runs offline to check it independently.
 * The status is always text (icons are decorative), the list is an ordered
 * list of articles named by check and status, and the verdict never reads
 * stronger than the weakest check. The summary (copy or download) is the shareable form: it uses
 * `<capsule_dir>` and `<local path>` in place of this host's paths, and carries
 * no access token. The JSON download (./safeExport.ts) is the machine-readable
 * copy: check names, statuses, digests and versions only, labelled as a copy of
 * what the server reported, not an independent proof.
 */
import { useCopyText } from '../../../lib/useCopyText';
import { useId, useState } from 'react';
import { clsx } from 'clsx';
import type { CapsuleVerifyResult } from '../../../lib/api';
import CopyButton from '../../ui/CopyButton';
import {
  BUNDLE_COMMAND_NOTE,
  NO_CLI_EQUIVALENT,
  STATUS_WORDS,
  buildTrustChecks,
  bundleVerifyCommand,
  summaryFilename,
  trustSummary,
  trustVerdict,
  validateCommand,
  type TrustStatus,
} from './checks';
import { verificationExportJson } from './safeExport';

const ACTION_CLASS =
  'text-xs px-2 py-1 rounded border border-[var(--color-border)] text-[var(--color-text-muted)] hover:text-[var(--color-text)] transition-colors';

const STATUS_ICON: Record<TrustStatus, string> = {
  passed: '✓',
  failed: '✗',
  not_established: '?',
  not_applicable: '–',
};

const STATUS_TEXT: Record<TrustStatus, string> = {
  passed: 'text-[var(--color-state-proven)]',
  failed: 'text-[var(--color-status-failure)]',
  not_established: 'text-[var(--color-state-not-verified)]',
  not_applicable: 'text-[var(--color-text-faint)]',
};

const VERDICT_TEXT = {
  passed: 'text-[var(--color-status-success)]',
  failed: 'text-[var(--color-status-failure)]',
  partial: 'text-[var(--color-status-pending)]',
  neutral: 'text-[var(--color-text-muted)]',
} as const;

function CopySummary({ text }: { text: string }) {
  const clip = useCopyText();
  const copyState = clip.stateOf();
  const copy = () => clip.copy(text);
  return (
    <>
      <button type="button" onClick={copy} className={ACTION_CLASS}>
        {copyState === 'copied' ? 'Summary copied' : copyState === 'failed' ? 'Copy failed: use Download' : 'Copy summary'}
      </button>
      {/* Always present, so a screen reader announces the change; a focused button's new text is not spoken. */}
      <span role="status" className="sr-only">
        {copyState === 'copied' ? 'Verification summary copied to the clipboard.'
          : copyState === 'failed' ? 'Clipboard unavailable. Download the summary instead.' : ''}
      </span>
    </>
  );
}

/** Saves `text` as a file: built in the browser, nothing is sent anywhere. */
function saveFile(text: string, filename: string, type: string) {
  const url = URL.createObjectURL(new Blob([text], { type }));
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  a.click();
  URL.revokeObjectURL(url);
}

/** Saves the same summary as a `.txt` file. */
function DownloadSummary({ text, filename }: { text: string; filename: string }) {
  return (
    <button
      type="button"
      onClick={() => saveFile(text, filename, 'text/plain;charset=utf-8')}
      className={ACTION_CLASS}
      data-testid="trust-summary-download"
    >
      Download summary
    </button>
  );
}

/** Saves the safe JSON copy; built on click, so its time is the time of the download. */
function DownloadJson({ build, filename }: { build: () => string; filename: string }) {
  return (
    <button
      type="button"
      onClick={() => saveFile(build(), filename, 'application/json')}
      className={ACTION_CLASS}
      data-testid="trust-export-json"
    >
      Download JSON
    </button>
  );
}

/**
 * The "Check it yourself" cell of one row: the offline command with a copy
 * button, or — for a check the CLI does not re-check — a sentence saying so,
 * never a stand-in command.
 */
export function CheckCommand({ command, noCommandReason }: { command: string | null; noCommandReason?: string }) {
  if (command === null) {
    return (
      <dd className="min-w-0 text-[var(--color-text-muted)]" data-testid="trust-no-cli-equivalent">
        {noCommandReason ?? NO_CLI_EQUIVALENT}
      </dd>
    );
  }
  return (
    <dd className="flex items-start gap-2 min-w-0">
      <code className="flex-1 min-w-0 break-all font-mono text-[10px] text-[var(--color-text)] bg-[var(--color-bg-sunken)] rounded px-1.5 py-1">
        {command}
      </code>
      <CopyButton text={command} label="Copy" />
    </dd>
  );
}

export default function TrustChecks({
  result,
  runId,
  capsulePath,
  captureIncomplete = false,
}: {
  result: CapsuleVerifyResult;
  runId: string;
  capsulePath?: string | null;
  /** #273: the capture stopped before its final manifest; never "every check passed". */
  captureIncomplete?: boolean;
}) {
  const headingId = useId();
  const checks = buildTrustChecks(result, capsulePath);
  const verdict = trustVerdict(result, checks, { captureIncomplete });
  const summary = trustSummary(runId, result, captureIncomplete);
  const summaryNoteId = `${headingId}-summary-note`;
  const verdictId = `${headingId}-verdict`;

  return (
    <section
      aria-labelledby={headingId}
      aria-describedby={verdictId}
      data-testid="trust-checks"
      className="rounded border border-[var(--color-border)] bg-[var(--color-bg)] p-3 space-y-3"
    >
      <header className="flex items-start justify-between gap-3 flex-wrap">
        <div className="space-y-1 min-w-0">
          <h4 id={headingId} className="text-xs font-medium text-[var(--color-text)]">
            Every check, one by one
          </h4>
          <p id={verdictId} data-testid="trust-verdict" className={clsx('text-xs font-medium', VERDICT_TEXT[verdict.tone])}>
            {verdict.headline}
          </p>
          <p className="text-[10px] text-[var(--color-text-muted)]">{verdict.detail}</p>
          {verdict.notCovered && (
            <p data-testid="trust-not-covered" className="text-[10px] text-[var(--color-status-pending)] break-all">{verdict.notCovered}</p>
          )}
        </div>
        <div className="space-y-1 text-right">
          <div role="group" aria-label="Share this verification" aria-describedby={summaryNoteId} className="flex gap-2 justify-end">
            <CopySummary text={summary} />
            <DownloadSummary text={summary} filename={summaryFilename(runId)} />
            <DownloadJson
              build={() => verificationExportJson(runId, result, { captureIncomplete })}
              filename={summaryFilename(runId, 'json')}
            />
          </div>
          <p id={summaryNoteId} className="text-[10px] text-[var(--color-text-faint)] max-w-[18rem]">
            For a review ticket: every check with its status in words. Local paths read
            &lt;capsule_dir&gt; or &lt;local path&gt;; no access token is included. The JSON is a
            copy of what the server reported (names, statuses, digests, versions), not an
            independent proof.
          </p>
        </div>
      </header>

      <p className="text-[10px] text-[var(--color-text-faint)]">
        {result.configured
          ? 'The dashboard server checked this capsule with this host’s novaseal.yaml (its logs and trust anchors).'
          : 'The dashboard server checked this capsule from its own files: no novaseal.yaml, local log or trust anchor on this host.'}{' '}
        To check it independently, copy the capsule directory to a machine you trust and run the command
        shown with each check. <code className="font-mono">nova verify</code> needs no server and no network;
        replace each <code className="font-mono">&lt;…&gt;</code> with your own file.
      </p>

      {/* Copy-only and always the placeholder: the view does not know where the bundle is. */}
      <div className="space-y-1 text-[10px] text-[var(--color-text-faint)]" data-testid="trust-bundle-command">
        <div className="flex flex-wrap items-start gap-2 min-w-0">
          <span className="whitespace-nowrap pt-1">Exported Evidence Bundle</span>
          <code className="flex-1 min-w-[10rem] break-all font-mono text-[10px] text-[var(--color-text)] bg-[var(--color-bg-sunken)] rounded px-1.5 py-1">
            {bundleVerifyCommand()}
          </code>
          <CopyButton text={bundleVerifyCommand()} label="Copy" />
        </div>
        <p>{BUNDLE_COMMAND_NOTE}</p>
      </div>

      {captureIncomplete && (
        <div className="flex flex-wrap items-start gap-2 min-w-0 text-[10px] text-[var(--color-text-faint)]" data-testid="trust-validate-command">
          <span className="whitespace-nowrap pt-1">Check completeness yourself</span>
          <code className="flex-1 min-w-[10rem] break-all font-mono text-[10px] text-[var(--color-text)] bg-[var(--color-bg-sunken)] rounded px-1.5 py-1">
            {validateCommand(capsulePath)}
          </code>
          <CopyButton text={validateCommand(capsulePath)} label="Copy" />
        </div>
      )}

      <ol className="space-y-2" aria-label="Verification checks">
        {checks.map((c) => {
          const nameId = `${headingId}-${c.id}`;
          const statusId = `${nameId}-status`;
          return (
            <li key={c.id}>
              <article
                aria-labelledby={`${nameId} ${statusId}`}
                data-testid={`trust-check-${c.id}`}
                data-status={c.status}
                className="rounded border border-[var(--color-border)] bg-[var(--color-bg-raised)] p-2.5 space-y-1.5"
              >
                <div className="flex items-baseline justify-between gap-2 flex-wrap">
                  <h5 id={nameId} className="text-xs text-[var(--color-text)]">{c.name}</h5>
                  <span id={statusId} className={clsx('text-xs font-medium whitespace-nowrap', STATUS_TEXT[c.status])}>
                    <span aria-hidden="true">{STATUS_ICON[c.status]} </span>
                    {STATUS_WORDS[c.status]}
                  </span>
                </div>
                <dl className="grid grid-cols-1 sm:grid-cols-[8rem_1fr] gap-x-3 gap-y-1 text-[11px]">
                  <dt className="text-[var(--color-text-faint)]">Reason</dt>
                  <dd className="text-[var(--color-text-muted)] break-words">{c.reason}</dd>
                  <dt className="text-[var(--color-text-faint)]">Looked at</dt>
                  <dd className="text-[var(--color-text-muted)] min-w-0">
                    <ul className="list-disc pl-4 space-y-0.5">
                      {c.evidence.map((e, i) => (
                        <li key={i} className="break-all font-mono text-[10px]">{e}</li>
                      ))}
                    </ul>
                  </dd>
                  <dt className="text-[var(--color-text-faint)]">How it was checked</dt>
                  <dd className="text-[var(--color-text-muted)] break-words">{c.method}</dd>
                  <dt className="text-[var(--color-text-faint)]">What it does not show</dt>
                  <dd className="text-[var(--color-text-muted)] break-words">{c.limitation}</dd>
                  <dt className="text-[var(--color-text-faint)]">In --json output</dt>
                  <dd className="min-w-0 break-all font-mono text-[10px] text-[var(--color-text-muted)]">
                    {c.jsonFields.length > 0 ? c.jsonFields.join(', ') : 'none'}
                  </dd>
                  <dt className="text-[var(--color-text-faint)]">Check it yourself</dt>
                  <CheckCommand command={c.command} noCommandReason={c.noCommandReason} />
                </dl>
              </article>
            </li>
          );
        })}
      </ol>
    </section>
  );
}
