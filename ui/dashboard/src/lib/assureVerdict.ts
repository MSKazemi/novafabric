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
