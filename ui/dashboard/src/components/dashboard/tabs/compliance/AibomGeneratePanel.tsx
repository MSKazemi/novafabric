import { useState } from 'react';
import { api } from '../../../../lib/api';
import { SuggestInput } from '../../../ui/SuggestInput';
import { FIELD_EDGE } from '../../../../lib/fieldClass';
import ActionGateNote, { useActionAvailability } from '../../../ui/ActionGateNote';
import { FEATURE_CAPABILITY } from '../../../../lib/featureGate';
import { novaCommand } from '../../../../lib/shell';
import { useCapsuleWord } from '../../../../lib/useCapsulePath';
import { ErrorBox } from '../../helpers';
import OperationStatus from '@/components/ui/OperationStatus';

// ---------- AIBOM generate panel (nova aibom generate — cap-008) ----------

export default function AibomGeneratePanel({ runIds }: { runIds: string[] }) {
  const [runId, setRunId] = useState('');
  const gate = useActionAvailability(FEATURE_CAPABILITY.aibomGenerate);
  const [all, setAll] = useState(false);
  const [force, setForce] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const capsule = useCapsuleWord(runId, runIds);
  const [result, setResult] = useState<Awaited<ReturnType<typeof api.aibomGenerate>> | null>(null);

  function handleGenerate() {
    const id = runId.trim();
    if (!all && !id) return;
    setLoading(true);
    setError(null);
    setResult(null);
    api.aibomGenerate(all ? { all: true, force } : { run_id: id, force })
      .then(r => setResult(r))
      .catch(e => setError(e.message ?? String(e)))
      .finally(() => setLoading(false));
  }

  return (
    <section className="rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-raised)] p-4 space-y-4">
      <div className="flex items-start justify-between gap-2">
        <div>
          <h3 className="text-xs font-semibold text-[var(--color-text)]">Generate AI-SBOM</h3>
          <p className="text-[10px] text-[var(--color-text-faint)] mt-0.5">
            Write CycloneDX 1.7 aibom.json per capsule (EU CRA SBOM duties apply from 2027-12-11) — <code className="font-mono">nova aibom generate</code>
          </p>
        </div>
        <span className="text-[9px] font-mono uppercase tracking-wider px-1.5 py-0.5 rounded border border-[var(--color-border)] text-[var(--color-text-faint)] shrink-0">
          cap-008
        </span>
      </div>

      <div className="flex gap-2 items-end">
        <div className="flex-1">
          <SuggestInput
            aria-label="Run ID"
            value={runId}
            onChange={setRunId}
            suggestions={runIds}
            placeholder="run_id"
            disabled={all}
            className={`${FIELD_EDGE} text-xs rounded bg-[var(--color-bg-sunken)] px-2.5 py-1.5 font-mono focus:outline-none w-full disabled:opacity-40 disabled:cursor-not-allowed`}
          />
        </div>
        <button
          type="button"
          onClick={handleGenerate}
          disabled={loading || (!all && !runId.trim()) || !gate.enabled}
          className="px-3 py-1.5 text-xs rounded border border-[var(--color-accent)] text-[var(--color-accent-on-tint)] bg-[color-mix(in_oklab,var(--color-accent)_10%,transparent)] hover:bg-[color-mix(in_oklab,var(--color-accent)_20%,transparent)] disabled:opacity-40 disabled:cursor-not-allowed transition-colors whitespace-nowrap"
        >
          {loading ? 'Generating…' : 'Generate'}
        </button>
        <OperationStatus busy={loading} name="AI-SBOM generation" done={result ? result.ok || 'AI-SBOM generation: finished with errors.' : null} />
      </div>
      <ActionGateNote availability={gate} />

      <div className="flex gap-4">
        <label className="flex items-center gap-2 cursor-pointer">
          <input
            type="checkbox"
            checked={all}
            onChange={e => setAll(e.target.checked)}
            className="rounded"
          />
          <span className="text-xs text-[var(--color-text-muted)]">All capsules</span>
        </label>
        <label className="flex items-center gap-2 cursor-pointer">
          <input
            type="checkbox"
            checked={force}
            onChange={e => setForce(e.target.checked)}
            className="rounded"
          />
          <span className="text-xs text-[var(--color-text-muted)]">Force regenerate</span>
        </label>
      </div>

      {error && (
        <ErrorBox size="compact" message={error} />
      )}

      {result && (
        <div className="space-y-3">
          <div className="grid grid-cols-3 gap-2">
            <div className="bg-[var(--color-bg-sunken)] rounded p-2 text-center">
              <div className="text-lg font-mono font-bold" style={{ color: 'var(--color-status-success)' }}>
                {result.written}
              </div>
              <div className="text-[9px] text-[var(--color-text-faint)] uppercase tracking-wider">written</div>
            </div>
            <div className="bg-[var(--color-bg-sunken)] rounded p-2 text-center">
              <div className="text-lg font-mono font-bold text-[var(--color-text-faint)]">{result.skipped}</div>
              <div className="text-[9px] text-[var(--color-text-faint)] uppercase tracking-wider">skipped</div>
            </div>
            <div className="bg-[var(--color-bg-sunken)] rounded p-2 text-center">
              <div
                className="text-lg font-mono font-bold"
                style={{ color: result.failed > 0 ? 'var(--color-status-failure)' : 'var(--color-text-faint)' }}
              >
                {result.failed}
              </div>
              <div className="text-[9px] text-[var(--color-text-faint)] uppercase tracking-wider">failed</div>
            </div>
          </div>

          {((result.datasets_left_out ?? 0) > 0 || (result.components_left_out ?? 0) > 0) && (
            <p role="status" className="text-[10px] text-[var(--color-status-warning)]">
              Not every list is complete. Left out to keep an AI-SBOM within its size limit:{' '}
              {result.datasets_left_out ?? 0} dataset(s), {result.components_left_out ?? 0} other component(s).
            </p>
          )}

          {result.path && (
            <p className="text-[10px] font-mono text-[var(--color-text-faint)]">
              path: {result.path}
            </p>
          )}

          {result.errors && result.errors.length > 0 && (
            <div className="space-y-1">
              {result.errors.map((err, i) => (
                <div
                  key={i}
                  className="text-[10px] font-mono text-[var(--color-status-failure)] bg-[color-mix(in_oklab,var(--color-status-failure)_8%,transparent)] rounded px-2 py-1"
                >
                  {err}
                </div>
              ))}
            </div>
          )}

          <p className="text-[10px] font-mono text-[var(--color-text-faint)]">
            $ {novaCommand('nova aibom generate', {
              args: !all && runId.trim() ? [capsule] : [],
              options: [all && '--all', force && '--force'],
            })}
          </p>
        </div>
      )}
    </section>
  );
}
