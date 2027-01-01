import { useState } from 'react';
import { api } from '../../../../lib/api';
import { SuggestInput } from '../../../ui/SuggestInput';
import CopyButton from '../../../ui/CopyButton';
import { FIELD_EDGE } from '../../../../lib/fieldClass';
import { ErrorBox } from '../../helpers';
import OperationStatus from '@/components/ui/OperationStatus';
import CliEquivalent from '@/components/ui/CliEquivalent';
import { novaCommand } from '@/lib/shell';
import { useCapsuleWord } from '@/lib/useCapsulePath';

// ---------- C2PA manifest export panel (nova export-c2pa) ----------

export default function C2paExportPanel({ runIds }: { runIds: string[] }) {
  const [runId, setRunId] = useState('');
  const [includeTrainingMining, setIncludeTrainingMining] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<{
    ok: boolean;
    run_id: string;
    manifest: object;
    note: string;
  } | null>(null);
  // The run the shown result or error is for: it shows only while the field still names
  // that run, so one run's manifest never sits under another run's ID.
  const [resultFor, setResultFor] = useState('');
  const current = resultFor !== '' && resultFor === runId.trim();
  const capsule = useCapsuleWord(runId, runIds, resultFor);

  // Outside the capsule: a sealed one refuses a new file inside it.
  const command = novaCommand('nova export-c2pa', {
    args: [capsule],
    options: [['--output', 'c2pa-manifest.json'], includeTrainingMining && '--training-mining'],
  });

  function handleExport() {
    const id = runId.trim();
    if (!id) return;
    setResultFor(id);
    setLoading(true);
    setError(null);
    setResult(null);
    api.exportC2pa(id, includeTrainingMining)
      .then(r => setResult(r))
      .catch(e => setError(e.message ?? String(e)))
      .finally(() => setLoading(false));
  }

  return (
    <section className="rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-raised)] p-4 space-y-4">
      <div className="flex items-start justify-between gap-2">
        <div>
          <h3 className="text-xs font-semibold text-[var(--color-text)]">C2PA Manifest Export</h3>
          <p className="text-[10px] text-[var(--color-text-faint)] mt-0.5">
            Export C2PA v2.3 content provenance manifest — mirrors <code className="font-mono">nova export-c2pa</code>
          </p>
        </div>
        <span className="text-[9px] font-mono uppercase tracking-wider px-1.5 py-0.5 rounded border border-[var(--color-border)] text-[var(--color-text-faint)] shrink-0">
          ADR-0074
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
            className={`${FIELD_EDGE} text-xs rounded bg-[var(--color-bg-sunken)] px-2.5 py-1.5 font-mono focus:outline-none w-full`}
          />
        </div>
        <button
          type="button"
          onClick={handleExport}
          disabled={loading || !runId.trim()}
          className="px-3 py-1.5 text-xs rounded border border-[var(--color-accent)] text-[var(--color-accent-on-tint)] bg-[color-mix(in_oklab,var(--color-accent)_10%,transparent)] hover:bg-[color-mix(in_oklab,var(--color-accent)_20%,transparent)] disabled:opacity-40 disabled:cursor-not-allowed transition-colors whitespace-nowrap"
        >
          {loading ? 'Exporting…' : 'Export C2PA Manifest'}
        </button>
        <OperationStatus busy={loading} name="C2PA export" done={result != null} />
      </div>
      <CliEquivalent command={command} />

      <label className="flex items-center gap-2 cursor-pointer">
        <input
          type="checkbox"
          checked={includeTrainingMining}
          onChange={e => setIncludeTrainingMining(e.target.checked)}
          className="rounded"
        />
        <span className="text-xs text-[var(--color-text-muted)]">Include training-mining:notAllowed assertion</span>
      </label>

      <p className="text-[10px] text-[var(--color-text-faint)]">
        C2PA v2.3 — ADR-0074 · unsigned manifest; supports EU AI Act Art.50 work (from 2026-08-02)
      </p>

      {error && current && (
        <ErrorBox size="compact" message={error} />
      )}

      {result && current && (
        <div className="space-y-2">
          <p className="text-[10px] font-mono text-[var(--color-text-faint)]">for run {resultFor}</p>
          <div className="flex items-center justify-between">
            <span className="text-[10px] text-[var(--color-text-faint)]">run_id: <span className="font-mono">{result.run_id}</span></span>
            <CopyButton text={JSON.stringify(result.manifest, null, 2)} />
          </div>
          <pre className="text-[10px] font-mono bg-[var(--color-bg-sunken)] rounded p-2 overflow-auto max-h-64 whitespace-pre-wrap break-all">
            {JSON.stringify(result.manifest, null, 2)}
          </pre>
          {result.note && (
            <p className="text-[10px] text-[var(--color-text-faint)]">{result.note}</p>
          )}
        </div>
      )}
    </section>
  );
}
