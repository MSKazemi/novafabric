import { installCommand, type ExtraRow } from './capabilities';

/** Failure kinds that get their own support-handoff guidance. */
export type SupportFailureKind = 'unauthorized' | 'forbidden' | 'timeout';

/**
 * Why the app is on the connect screen. The kind is classified where the error
 * is caught: the message alone cannot be turned back into it.
 */
export interface ConnectFailure {
  message: string;
  kind: SupportFailureKind | null;
}

/**
 * Classify an error from the connect and doctor requests, using `status` on
 * ServeApiError and the `name` of ServeTimeoutError (lib/api.ts). Returns null
 * for anything else, so the caller keeps its generic guidance. Pure; never
 * reads the message text.
 */
export function classifySupportFailure(error: unknown): SupportFailureKind | null {
  if (typeof error !== 'object' || error === null) return null;
  const { status, name } = error as { status?: unknown; name?: unknown };
  if (status === 401) return 'unauthorized';
  if (status === 403) return 'forbidden';
  if (name === 'TimeoutError') return 'timeout';
  return null;
}

/** One optional extra that `/api/doctor` → `extras` reports as not installed. */
export interface MissingExtra {
  name: string;
  /** Distribution names the server says are absent; may be empty. */
  missing: string[];
  /** The install command, quoted exactly as `nova doctor --check-extras` prints it. */
  install: string;
}

/** A normalized extra name (PEP 685): lowercase letters and digits, single hyphens. */
const EXTRA_NAME = /^[a-z0-9]+(?:-[a-z0-9]+)*$/;

/**
 * The extras a doctor result reports as not installed, in the server's order.
 *
 * Only a row with `installed === false` counts: an absent or empty report (an
 * older server, a source checkout) means "unknown", never "missing". The
 * command is rebuilt from a validated name with `installCommand`, the same
 * quoting as the backend's `install_command`, so the clipboard can only ever
 * hold `pip install 'novafabric[<extra>]'` and never server-supplied text.
 * A row whose name is not a normalized extra name is dropped. Pure.
 */
export function missingOptionalExtras(rows: ExtraRow[] | null | undefined): MissingExtra[] {
  if (!Array.isArray(rows)) return [];
  const out: MissingExtra[] = [];
  for (const row of rows) {
    if (typeof row !== 'object' || row === null || row.installed !== false) continue;
    if (typeof row.name !== 'string' || row.name === 'all' || !EXTRA_NAME.test(row.name)) continue;
    const missing = Array.isArray(row.missing)
      ? row.missing.filter((m): m is string => typeof m === 'string')
      : [];
    out.push({ name: row.name, missing, install: installCommand(row.name) });
  }
  return out;
}

/** Checks that only state a posture: the server sends `ok: true` whatever it finds. */
const INFORMATIONAL_CHECKS: ReadonlySet<string> = new Set(['cap003_gdpr_legal_review']);

export function isInformationalCheck(check: { name: string }): boolean {
  return INFORMATIONAL_CHECKS.has(check.name);
}

/**
 * A doctor result in one sentence, for a screen reader: the result replaces the
 * page's content without moving focus when nothing failed. Empty when there is
 * no result. Counts only what the server listed; the overall verdict has its own text.
 */
export function doctorResultText(checks: ReadonlyArray<{ name: string; ok: boolean }> | null): string {
  if (checks === null) return '';
  const judged = checks.filter((c) => !isInformationalCheck(c));
  const failed = judged.filter((c) => !c.ok).map((c) => c.name);
  const text = `Diagnostics finished: ${judged.length - failed.length} of ${judged.length} checks ok`;
  return failed.length > 0 ? `${text}. Failed: ${failed.join(', ')}.` : `${text}.`;
}

/** The support-handoff context a doctor result calls for. */
export type DoctorSupportContext = SupportFailureKind | 'health' | 'missing-extra';

/**
 * Which handoff a doctor result needs, or null when none is due.
 *
 * Precedence: a failed request (its classified kind, else `health`), then a
 * failed overall verdict or any failed check (`health`), then an optional
 * extra reported as not installed (`missing-extra`). A missing extra never
 * turns a result into a failure, and never hides one: it is reported only
 * when nothing failed.
 */
export function doctorSupportContext(input: {
  requestFailed: boolean;
  errorKind: SupportFailureKind | null;
  ok: boolean | null;
  checks: ReadonlyArray<{ ok: boolean }> | null;
  missingExtras: readonly MissingExtra[];
}): DoctorSupportContext | null {
  if (input.requestFailed) return input.errorKind ?? 'health';
  if (input.ok === false || (input.checks ?? []).some((c) => !c.ok)) return 'health';
  if (input.missingExtras.length > 0) return 'missing-extra';
  return null;
}
