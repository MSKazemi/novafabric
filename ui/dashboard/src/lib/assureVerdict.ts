/**
 * How a `nova assure` report is headlined. The report's `overall_status` is PASS when
 * no check failed or warned, even if checks were skipped, so a PASS is only shown as
 * one when every check was assessed.
 */
export type AssureTone = 'success' | 'failure' | 'warning' | 'muted';

export interface AssureReportBody {
  overall_status?: string;
  pass_count?: number;
  warn_count?: number;
  fail_count?: number;
  skip_count?: number;
  not_assessed?: string[];
  results?: Array<{ check_id: string; status: string }>;
  integrity?: string;
  integrity_detail?: string[];
  signer_trust?: string;
  completeness?: string;
  completeness_detail?: string[];
}

/** A seal that verifies says nothing about who signed: the signer is worded on its own. */
const INTEGRITY_TEXT: Record<string, string> = {
  unsealed: 'unsealed — there is no seal to compare the files with',
  digests_match: 'the seal verifies and the sealed evidence digests match the files',
  no_digests: 'not a pass — an earlier report: the seal recorded no evidence digests, so no file was checked',
  digest_mismatch: 'FAIL — the capsule differs from what was sealed',
  seal_invalid: 'FAIL — the seal does not verify',
  unbound_evidence: 'FAIL — the seal does not cover evidence the checks read',
  unverifiable: 'FAIL — the seal, or its removal, cannot be checked',
};
const FAILING_INTEGRITY = new Set(['digest_mismatch', 'seal_invalid', 'unbound_evidence', 'unverifiable']);

export function assureIntegrity(report: AssureReportBody): { text: string; tone: AssureTone } | null {
  const state = report.integrity;
  if (!state || state === 'not_checked') return null;
  const failing = FAILING_INTEGRITY.has(state);
  const detail = failing && report.integrity_detail?.length ? `: ${report.integrity_detail.join('; ')}` : '';
  const signer = report.signer_trust === 'self-asserted' ? ' — no trust anchor vouches for who signed' : '';
  return { text: `Integrity: ${INTEGRITY_TEXT[state] ?? state}${detail}${signer}`, tone: failing ? 'failure' : 'muted' };
}

/** A report never claims its evidence is complete; it says so when it sees that it is not. */
export function assureCompleteness(report: AssureReportBody): { text: string; tone: AssureTone } | null {
  if (!report.completeness) return null;
  if (report.completeness !== 'incomplete') {
    return { text: 'Completeness: unknown — a capsule cannot show that every event was recorded', tone: 'muted' };
  }
  const detail = report.completeness_detail?.length ? `: ${report.completeness_detail.join('; ')}` : '';
  return { text: `Completeness: FAIL — evidence is missing or unreadable${detail}`, tone: 'failure' };
}

export interface AssureVerdict {
  label: string;
  tone: AssureTone;
  notAssessed: string[];
}

export const ASSURE_TONE_COLOR: Record<AssureTone, string> = {
  success: 'var(--color-status-success)',
  failure: 'var(--color-status-failure)',
  warning: 'var(--color-status-warning)',
  muted: 'var(--color-text-muted)',
};

export function assureVerdict(report: AssureReportBody): AssureVerdict {
  const rows = report.results ?? [];
  const notAssessed =
    report.not_assessed ?? rows.filter((r) => r.status === 'SKIP').map((r) => r.check_id);
  const counted =
    (report.pass_count ?? 0) + (report.warn_count ?? 0) + (report.fail_count ?? 0) + (report.skip_count ?? 0);
  const total = rows.length || counted;
  const skipped = Math.max(notAssessed.length, report.skip_count ?? 0);
  const verdict = (label: string, tone: AssureTone): AssureVerdict => ({ label, tone, notAssessed });

  if (report.overall_status === 'FAIL') return verdict('FAIL', 'failure');
  if (report.overall_status === 'WARN') return verdict('WARN', 'warning');
  if (report.overall_status !== 'PASS') return verdict(report.overall_status ?? 'No verdict', 'muted');
  if (total === 0) return verdict('No check results', 'muted');
  if (skipped === 0) return verdict('PASS', 'success');
  if (skipped >= total) return verdict('Nothing assessed', 'muted');
  return verdict(`PASS · ${total - skipped} of ${total} assessed`, 'warning');
}

/** A `nova assure` report in one sentence, for a status line: the headline, and any FAIL under it. */
export function assureSpoken(report: AssureReportBody): string {
  if (!report.overall_status) return 'Assurance checks: no verdict.';
  const failed = [assureIntegrity(report), assureCompleteness(report)]
    .filter((line) => line?.tone === 'failure')
    .map((line) => line?.text);
  return `Assurance checks: ${[assureVerdict(report).label, ...failed].join('. ')}.`;
}
