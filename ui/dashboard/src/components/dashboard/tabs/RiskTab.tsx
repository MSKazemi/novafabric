/**
 * Risk & Assurance — surfaces the run-level safety/risk commands:
 *   nova assure        → OWASP Top 10 for LLMs evidence checks
 *   nova scan-secrets  → secret/PII findings in the redaction log
 *   nova diagnose      → failure attribution (ADR-0084)
 *   nova classify      → EU AI Act / NIST risk-tier classification
 *   nova mcp scan      → MCP supply-chain risk
 */
import { useEffect, useState } from 'react';
import type { Tab } from '../Sidebar';
import { api } from '../../../lib/api';
import { useMutation } from '../../../lib/useMutation';
import { useUrlState } from '../../../lib/useUrlState';
import TabShell from './TabShell';
import ResultCard from './ResultCard';
import ScanCoverage, { scanIsPartial, scanSpoken } from '../trust/ScanCoverage';
import SealStatusNotice from '../../ui/SealStatusNotice';
import ActionButton from '../../ui/ActionButton';
import LoadError from '../../ui/LoadError';
import { FIELD_EDGE } from '../../../lib/fieldClass';
import { ASSURE_TONE_COLOR, assureCompleteness, assureIntegrity, assureVerdict, assureSpoken, type AssureReportBody } from '../../../lib/assureVerdict';
import { readFailureText } from '../../../lib/capabilityState';
import { ErrorBox } from '../helpers';
import EmptyState from '../../ui/EmptyState';
import { useSpokenEnd } from '@/components/ui/useStartAnnouncement';

function StatusChip({ status }: { status: string }) {
  const s = status.toLowerCase();
  const tone =
    s.includes('pass') || s === 'ok' ? 'var(--color-status-success)'
    : s.includes('fail') || s.includes('critical') || s.includes('high') ? 'var(--color-status-failure)'
    : 'var(--color-text-muted)';
  return <span className="font-mono text-[10px] uppercase" style={{ color: tone }}>{status}</span>;
}

/** The assurance headline: a PASS with skipped checks is qualified and they are named. */
function AssureHeadline({ report }: { report: AssureReportBody }) {
  const verdict = assureVerdict(report);
  const integrity = assureIntegrity(report);
  const completeness = assureCompleteness(report);
  return (
    <>
      <div className="flex items-center gap-3 mb-1">
        <span
          data-testid="assure-verdict"
          data-tone={verdict.tone}
          className="font-mono text-[10px] uppercase"
          style={{ color: ASSURE_TONE_COLOR[verdict.tone] }}
        >
          {verdict.label}
        </span>
        <span className="text-[10px] text-[var(--color-text-faint)]">
          {report.pass_count ?? 0} pass · {report.fail_count ?? 0} fail · {report.warn_count ?? 0} warn · {report.skip_count ?? 0} skip
        </span>
      </div>
      {integrity && (
        <p data-testid="assure-integrity" className="font-mono text-[10px] break-words" style={{ color: ASSURE_TONE_COLOR[integrity.tone] }}>
          {integrity.text}
        </p>
      )}
      {completeness && (
        <p data-testid="assure-completeness" className="font-mono text-[10px] break-words" style={{ color: ASSURE_TONE_COLOR[completeness.tone] }}>
          {completeness.text}
        </p>
      )}
      {verdict.notAssessed.length > 0 && (
        <p data-testid="assure-not-assessed" className="font-mono text-[10px] text-[var(--color-status-warning)]">
          Not assessed: {verdict.notAssessed.join(', ')}
        </p>
      )}
    </>
  );
}

type Check = 'assure' | 'scan' | 'diagnose' | 'classify';

export default function RiskTab({ onNavigate }: { onNavigate?: (t: Tab) => void }) {
  const [runId, setRunId] = useUrlState('run_id', '');
  const [vocabularies, setVocabularies] = useState<Array<{ framework: string; version: string; reference: string }>>([]);
  // A failed read is not "no vocabularies": say it failed.
  const [vocabError, setVocabError] = useState<string | null>(null);

  useEffect(() => {
    api.governanceVocabularies()
      .then((r) => {
        if (r.ok === false) {
          setVocabError('the server reported a failure (ok: false)');
          return;
        }
        setVocabularies(r.vocabularies ?? []);
      })
      .catch((e: unknown) => setVocabError(readFailureText(e)));
  }, []);

  const assure = useMutation((rid: string) => api.assureRun(rid), { silentSuccess: true });
  const scan = useMutation((rid: string) => api.scanSecrets(rid), { silentSuccess: true });
  const diagnose = useMutation((rid: string) => api.diagnose(rid), { silentSuccess: true });
  const classify = useMutation((rid: string) => api.classifyFromCapsule(rid), { silentSuccess: true });

  useSpokenEnd(assure.pending, assure.result && !assure.error ? assureSpoken(assure.result) : null);
  useSpokenEnd(scan.pending, scan.result && !scan.error ? scanSpoken(scan.result) : null);
  useSpokenEnd(diagnose.pending, diagnose.result && !diagnose.error ? 'Failure attribution: finished.' : null);
  useSpokenEnd(classify.pending, classify.result && !classify.error ? 'Risk-tier classification: finished.' : null);

  const rid = runId.trim();
  const disabled = !rid;

  // The run each check was last started for. A result is shown only while the Run ID
  // field still names that run, and its card names it: after the field changes, a
  // result for the previous run must not sit unlabelled beside one for the new run.
  const [ranFor, setRanFor] = useState<Record<Check, string>>({ assure: '', scan: '', diagnose: '', classify: '' });
  const start = (check: Check, run: () => unknown) => {
    setRanFor((prev) => ({ ...prev, [check]: rid }));
    run();
  };
  const shows = (check: Check) => ranFor[check] !== '' && ranFor[check] === rid;

  return (
    <TabShell
      title="Risk & Assurance"
      subtitle="Run safety, secret-leak, failure-attribution, and risk-tier checks against a capture."
      cli={['nova assure', 'nova scan-secrets', 'nova diagnose', 'nova classify', 'nova mcp scan']}
      help="Enter a run ID, then run OWASP LLM assurance, a secret/PII scan, failure attribution, or risk-tier classification. MCP scanning takes a server manifest."
    >
      <div className="flex flex-wrap items-end gap-2">
        <label className="flex flex-col gap-1 text-[10px] text-[var(--color-text-faint)]">
          Run ID
          <input
            value={runId}
            onChange={(e) => setRunId(e.target.value)}
            placeholder="01JABC…"
            className={`${FIELD_EDGE} w-64 px-2 py-1 text-xs font-mono rounded bg-[var(--color-bg)] text-[var(--color-text)]`}
          />
        </label>
        <ActionButton onClick={() => start('assure', () => assure.run(rid))} pending={assure.pending} disabled={disabled} variant="primary">Assure</ActionButton>
        <ActionButton onClick={() => start('scan', () => scan.run(rid))} pending={scan.pending} disabled={disabled}>Scan secrets</ActionButton>
        <ActionButton onClick={() => start('diagnose', () => diagnose.run(rid))} pending={diagnose.pending} disabled={disabled}>Diagnose</ActionButton>
        <ActionButton onClick={() => start('classify', () => classify.run(rid))} pending={classify.pending} disabled={disabled}>Classify</ActionButton>
        {onNavigate && (
          <ActionButton onClick={() => onNavigate('runs')} variant="ghost" size="sm">Browse runs →</ActionButton>
        )}
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-2 gap-3">
        {/* Assurance */}
        {assure.result && shows('assure') && (
          <ResultCard title="OWASP LLM Assurance" runId={ranFor.assure}>
            {assure.result.overall_status ? (
              <AssureHeadline report={assure.result} />
            ) : (
              <StatusChip status={assure.result.ok ? 'ok' : 'stub'} />
            )}
            {(assure.result.results ?? []).slice(0, 12).map((c) => (
              <div key={c.check_id} className="flex items-center gap-2 font-mono text-[10px]">
                <StatusChip status={c.status} />
                <span className="truncate">{c.check_id}: {c.message}</span>
              </div>
            ))}
            {(assure.result.error ?? assure.result.reason) && (
              <p className="text-[var(--color-text-faint)]">{assure.result.error ?? assure.result.reason}</p>
            )}
          </ResultCard>
        )}

        {/* Scan secrets */}
        {scan.result && shows('scan') && (
          <ResultCard title="Secret / PII scan" runId={ranFor.scan}>
            <div className="flex items-center gap-3 mb-1">
              <span
                className={scan.result.triggered
                  ? 'text-[var(--color-status-failure)]'
                  : scanIsPartial(scan.result)
                    ? 'text-[var(--color-status-pending)]'
                    : 'text-[var(--color-status-success)]'}
              >
                {scan.result.findings_count?.total ?? 0} findings
              </span>
              {scan.result.fail_on && <span className="text-[10px] text-[var(--color-text-faint)]">fail-on: {scan.result.fail_on}</span>}
            </div>
            <ScanCoverage data={scan.result} />
            {scan.result.findings.slice(0, 12).map((f, i) => (
              <div key={`${f.rule_id}-${i}`} className="flex items-center gap-2 font-mono text-[10px]">
                <StatusChip status={f.severity} />
                <span className="truncate">{f.rule_id} → {f.target_ref}</span>
              </div>
            ))}
          </ResultCard>
        )}

        {/* Diagnose */}
        {diagnose.result && shows('diagnose') && (
          <ResultCard title="Failure attribution" runId={ranFor.diagnose}>
            <SealStatusNotice source={diagnose.result} />
            {diagnose.result.ok
              ? <pre className="whitespace-pre-wrap font-mono text-[10px] text-[var(--color-text-muted)] max-h-60 overflow-auto">{JSON.stringify(diagnose.result.attribution, null, 2)}</pre>
              : <ErrorBox message={diagnose.result.error ?? 'the server reported a failure (ok: false)'} />}
          </ResultCard>
        )}

        {/* Classify */}
        {classify.result && shows('classify') && (
          <ResultCard title="Risk-tier classification" runId={ranFor.classify}>
            <SealStatusNotice source={classify.result} />
            <pre className="whitespace-pre-wrap font-mono text-[10px] text-[var(--color-text-muted)] max-h-60 overflow-auto">{JSON.stringify(classify.result.result, null, 2)}</pre>
          </ResultCard>
        )}
      </div>

      {/* Vocabularies reference */}
      <section className="rounded border border-[var(--color-border)] p-4 space-y-2">
        <h3 className="text-xs font-semibold text-[var(--color-text-muted)] uppercase tracking-wider">Classification vocabularies</h3>
        {vocabError ? (
          <LoadError what="the vocabularies" error={vocabError} />
        ) : vocabularies.length === 0 ? (
          <EmptyState variant="inline" message="No vocabularies loaded." />
        ) : (
          <div className="flex flex-wrap gap-2">
            {vocabularies.map((v) => (
              <span key={`${v.framework}-${v.version}`} className="text-[10px] font-mono px-2 py-1 rounded bg-[var(--color-bg-sunken)] text-[var(--color-text-muted)]">
                {v.framework} {v.version}
              </span>
            ))}
          </div>
        )}
      </section>
    </TabShell>
  );
}
