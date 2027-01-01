/**
 * The Eval screen, for the `nova eval` command group:
 *   nova eval list     → registered suite adapters
 *   nova eval run      → run a suite against a captured run
 *   nova eval compare  → statistical baseline-vs-candidate regression check
 *   nova score submit  → append an externally computed score (./eval/SubmitScoreForm)
 */
import { useEffect, useMemo, useState } from 'react';
import { api } from '../../../lib/api';
import { useMutation } from '../../../lib/useMutation';
import TabShell from './TabShell';
import DataTable, { type Column } from '../../ui/DataTable';
import ActionButton from '../../ui/ActionButton';
import ActionGateNote, { useActionAvailability } from '../../ui/ActionGateNote';
import { FEATURE_CAPABILITY } from '../../../lib/featureGate';
import EmptyState from '../../ui/EmptyState';
import { FIELD_EDGE } from '../../../lib/fieldClass';
import SubmitScoreForm from './eval/SubmitScoreForm';
import EvalEvidence from './eval/EvalEvidence';
import { HEADING } from './eval/reads';
import { useSpokenEnd } from '@/components/ui/useStartAnnouncement';
import CliEquivalent from '@/components/ui/CliEquivalent';
import { novaCommand, orPlaceholder, placeholder } from '@/lib/shell';
import { useCapsuleWord } from '../../../lib/useCapsulePath';

interface Suite {
  suite_id: string;
  version: string | null;
  oci_digest: string | null;
  entry_point: string;
  error?: string;
}

export default function EvalTab({ onOpenForm }: { onOpenForm?: (command: string) => void }) {
  const [suites, setSuites] = useState<Suite[]>([]);
  const [suitesLoading, setSuitesLoading] = useState(true);
  const [suitesError, setSuitesError] = useState<string | null>(null);

  const [runId, setRunId] = useState('');
  const [suite, setSuite] = useState('');
  const [baseline, setBaseline] = useState('');
  const [candidate, setCandidate] = useState('');
  const [alpha, setAlpha] = useState('0.05');
  const [ranFor, setRanFor] = useState('');
  const capsule = useCapsuleWord(runId, [], ranFor);

  // Only a read that was asked for is spoken, not the one made when the page opens.
  const [asked, setAsked] = useState(false);
  useSpokenEnd(suitesLoading, asked && !suitesError ? `Eval suites: ${suites.length || 'none'} listed.` : null);
  const loadSuites = (say = false) => {
    setAsked(say);
    setSuitesLoading(true);
    setSuitesError(null);
    api.evalSuites()
      .then((r) => setSuites(r.suites ?? []))
      .catch((e) => setSuitesError(e instanceof Error ? e.message : String(e)))
      .finally(() => setSuitesLoading(false));
  };
  useEffect(() => loadSuites(), []);

  const runGate = useActionAvailability(FEATURE_CAPABILITY.evalRun);
  const runEval = useMutation(
    (rid: string, s: string) => api.evalRun(rid, s),
    {
      successMessage: 'Eval passed',
      failureOf: (r) => (r.result.passed ? null : 'Eval ran (failed thresholds)'),
    },
  );
  const compare = useMutation(
    (b: string, c: string, a: number) => api.evalCompare(b, c, a),
    {
      successMessage: 'No regression',
      failureOf: (r) =>
        r.comparable === false ? 'Cannot compare' : r.regression_detected ? 'Regression detected' : null,
    },
  );

  const suiteColumns = useMemo<Column<Suite>[]>(() => [
    { key: 'suite_id', header: 'Suite', className: 'flex-1', sortValue: (r) => r.suite_id,
      render: (r) => <span className="font-mono truncate" title={r.suite_id}>{r.suite_id}</span> },
    { key: 'version', header: 'Version', className: 'w-24', render: (r) => r.version ?? '—' },
    { key: 'oci_digest', header: 'OCI digest', className: 'w-40',
      render: (r) => <span className="font-mono text-[10px] text-[var(--color-text-faint)] truncate">{r.oci_digest ?? '—'}</span> },
    { key: 'entry_point', header: 'Entry point', className: 'flex-1',
      render: (r) => <span className="font-mono text-[10px] truncate" title={r.entry_point}>{r.entry_point}</span> },
  ], []);

  return (
    <TabShell
      title="Evaluation"
      subtitle="How good is a run, by which scorer, and can you trust the score?"
      cli={['nova eval score list', 'nova eval card verify', 'nova eval list', 'nova eval run', 'nova eval compare', 'nova score submit']}
      help="Standard suites (GAIA, SWE-bench, AgentBench, MMLU, Smoke) run in OCI-pinned containers. Compare uses a paired statistical test to flag significant regressions."
      actions={<ActionButton onClick={() => loadSuites(true)} pending={suitesLoading} variant="ghost" size="sm">Refresh suites</ActionButton>}
    >
      <EvalEvidence onOpenForm={onOpenForm}>
      {/* Suites */}
      <section className="space-y-2">
        <h3 className={HEADING}>Registered suites</h3>
        <DataTable
          columns={suiteColumns}
          rows={suites}
          rowKey={(r) => r.suite_id}
          loading={suitesLoading}
          error={suitesError}
          onRetry={() => loadSuites(true)}
          maxHeight={240}
          minWidth={840}
          empty={<EmptyState message="No eval suites registered." />}
        />
      </section>

      {/* Run */}
      <section className="space-y-2 rounded border border-[var(--color-border)] p-4">
        <h3 className={HEADING}>Run a suite</h3>
        <div className="flex flex-wrap items-end gap-2">
          <label className="flex flex-col gap-1 text-[10px] text-[var(--color-text-faint)]">
            Run ID
            <input
              value={runId}
              onChange={(e) => setRunId(e.target.value)}
              placeholder="01JABC…"
              className={`${FIELD_EDGE} w-56 px-2 py-1 text-xs font-mono rounded bg-[var(--color-bg)] text-[var(--color-text)]`}
            />
          </label>
          <label className="flex flex-col gap-1 text-[10px] text-[var(--color-text-faint)]">
            Suite
            <select
              value={suite}
              onChange={(e) => setSuite(e.target.value)}
              className={`${FIELD_EDGE} w-44 px-2 py-1 text-xs rounded bg-[var(--color-bg)] text-[var(--color-text)]`}
            >
              <option value="">Select suite…</option>
              {suites.map((s) => <option key={s.suite_id} value={s.suite_id}>{s.suite_id}</option>)}
            </select>
          </label>
          <ActionButton
            onClick={() => { setRanFor(runId.trim()); runEval.run(runId.trim(), suite); }}
            pending={runEval.pending}
            disabled={!runId.trim() || !suite || !runGate.enabled}
            variant="secondary"
          >
            Run eval
          </ActionButton>
        </div>
        <ActionGateNote availability={runGate} />
        <CliEquivalent
          command={novaCommand('nova eval run', {
            args: [capsule],
            options: [['--suite', orPlaceholder(suite, 'suite_id')]],
          })}
        />
        {runEval.result && (
          <div className="mt-2 rounded border border-[var(--color-border)] bg-[var(--color-bg-sunken)] p-3 text-xs space-y-1">
            <div className="flex items-center gap-2">
              <span className={runEval.result.result.passed ? 'text-[var(--color-status-success)]' : 'text-[var(--color-status-failure)]'}>
                {runEval.result.result.passed ? '✓ passed' : '✗ failed'}
              </span>
              <span className="font-mono text-[var(--color-text-faint)]">{runEval.result.result.suite_id}</span>
            </div>
            {runEval.result.result.metrics.map((m) => (
              <div key={m.name} className="flex items-center gap-2 font-mono text-[10px]">
                <span className="w-40 truncate">{m.name}</span>
                <span className={m.passed ? 'text-[var(--color-status-success)]' : 'text-[var(--color-status-failure)]'}>
                  {m.value} {m.unit} (≥ {m.threshold}) {m.passed ? 'passed' : 'failed'}
                </span>
              </div>
            ))}
          </div>
        )}
      </section>

      {/* Compare */}
      <section className="space-y-2 rounded border border-[var(--color-border)] p-4">
        <h3 className={HEADING}>Compare (regression check)</h3>
        <div className="grid grid-cols-1 md:grid-cols-2 gap-2">
          <label className="flex flex-col gap-1 text-[10px] text-[var(--color-text-faint)]">
            Baseline results JSON
            <textarea
              value={baseline}
              onChange={(e) => setBaseline(e.target.value)}
              rows={4}
              placeholder='{"metrics": [...]}'
              className={`${FIELD_EDGE} px-2 py-1 text-[10px] font-mono rounded bg-[var(--color-bg)] text-[var(--color-text)]`}
            />
          </label>
          <label className="flex flex-col gap-1 text-[10px] text-[var(--color-text-faint)]">
            Candidate results JSON
            <textarea
              value={candidate}
              onChange={(e) => setCandidate(e.target.value)}
              rows={4}
              placeholder='{"metrics": [...]}'
              className={`${FIELD_EDGE} px-2 py-1 text-[10px] font-mono rounded bg-[var(--color-bg)] text-[var(--color-text)]`}
            />
          </label>
        </div>
        <div className="flex items-end gap-2">
          <label className="flex flex-col gap-1 text-[10px] text-[var(--color-text-faint)]">
            Alpha
            <input
              value={alpha}
              onChange={(e) => setAlpha(e.target.value)}
              className={`${FIELD_EDGE} w-20 px-2 py-1 text-xs font-mono rounded bg-[var(--color-bg)] text-[var(--color-text)]`}
            />
          </label>
          <ActionButton
            onClick={() => compare.run(baseline, candidate, Number(alpha) || 0.05)}
            pending={compare.pending}
            disabled={!baseline.trim() || !candidate.trim()}
            variant="secondary"
          >
            Compare
          </ActionButton>
        </div>
        <CliEquivalent
          command={novaCommand('nova eval compare', {
            args: [placeholder('baseline.json'), placeholder('candidate.json')],
            options: [(Number(alpha) || 0.05) !== 0.05 && ['--alpha', String(Number(alpha))]],
          })}
          note="save the two results to files first"
        />
        {compare.result?.metrics && (
          <div className="mt-2 rounded border border-[var(--color-border)] bg-[var(--color-bg-sunken)] p-3 text-[10px] font-mono space-y-1">
            <div className={compare.result.ok === false || compare.result.regression_detected || compare.result.comparable === false ? 'text-[var(--color-status-failure)]' : 'text-[var(--color-status-success)]'}>
              {compare.result.summary ?? (compare.result.comparable === false ? 'Cannot compare' : compare.result.regression_detected ? 'Regression detected' : 'No regression')}
            </div>
            {compare.result.metrics.map((m) => (
              <div key={m.name} className="flex items-center gap-2">
                <span className="w-36 truncate">{m.name}</span>
                <span>{m.baseline_value} → {m.candidate_value}</span>
                {compare.result?.comparable === false ? (
                  <span className="text-[var(--color-text-faint)]">Δ{m.delta.toFixed(3)} (not judged)</span>
                ) : (
                  <span className={m.significant ? 'text-[var(--color-status-failure)]' : 'text-[var(--color-text-faint)]'}>
                    Δ{m.delta.toFixed(3)} {m.p_value != null ? `(p=${m.p_value.toFixed(3)})` : ''}{m.significant && ' significant'}
                  </span>
                )}
              </div>
            ))}
          </div>
        )}
      </section>

      <SubmitScoreForm />
      </EvalEvidence>
    </TabShell>
  );
}
