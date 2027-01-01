import { useState, useEffect } from 'react';
import { api } from '../../../../lib/api';
import { isRefusal } from '../../../../lib/freshness';
import { ErrorBox } from '../../helpers';
import OperationStatus, { BusyDots } from '@/components/ui/OperationStatus';

// ---------- AIBOM status panel (nova aibom status — cap-008) ----------

/** One count; a gap is highlighted only when there is one. */
function Count({ label, value, color }: { label: string; value: number; color?: string }) {
  const gap = value > 0 ? 'var(--color-status-warning)' : 'var(--color-text-faint)';
  return (
    <div className="bg-[var(--color-bg-sunken)] rounded p-2 text-center">
      <div className="text-lg font-mono font-bold" style={{ color: color ?? gap }}>{value}</div>
      <div className="text-2xs text-[var(--color-text-faint)] uppercase tracking-wider">{label}</div>
    </div>
  );
}

export default function AIBOMStatusPanel() {
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<Awaited<ReturnType<typeof api.aibomStatus>> | null>(null);

  function handleLoad() {
    setLoading(true);
    setError(null);
    api.aibomStatus()
      .then(r => setResult(r))
      .catch(e => {
        if (isRefusal(e)) setResult(null);
        setError(e.message ?? String(e));
      })
      .finally(() => setLoading(false));
  }

  useEffect(() => { handleLoad(); }, []);

  const coverageColor = result
    ? result.coverage_status === 'complete' ? 'var(--color-status-success)'
    : result.coverage_status === 'no_capsules' ? 'var(--color-text-faint)'
    : 'var(--color-status-warning)'
    : undefined;

  return (
    <section className="rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-raised)] p-4 space-y-3">
      <div className="flex items-start justify-between gap-2">
        <div>
          <h3 className="text-xs font-semibold text-[var(--color-text)]">AI-SBOM Coverage Status</h3>
          <p className="text-[10px] text-[var(--color-text-faint)] mt-0.5">
            CRA SBOM compliance coverage — mirrors <code className="font-mono">nova aibom status</code>
          </p>
        </div>
        <button
          type="button"
          onClick={handleLoad}
          disabled={loading}
          className="text-[10px] px-2 py-1 rounded border border-[var(--color-border)] text-[var(--color-text-muted)] hover:text-[var(--color-text)] disabled:opacity-40 transition-colors shrink-0"
        >
          {loading ? <BusyDots label="Refresh" /> : 'Refresh'}
        </button>
        <OperationStatus busy={loading} name="AI-SBOM status" done={result != null && !error} />
      </div>

      {error && (
        <ErrorBox size="compact" message={error} />
      )}

      {result && (
        <div className="space-y-3">
          <div className="grid grid-cols-5 gap-2">
            <Count label="total" value={result.total_capsules} color="var(--color-text)" />
            <Count label="with AIBOM" value={result.capsules_with_aibom} color="var(--color-status-success)" />
            <Count label="missing" value={result.capsules_missing_aibom} />
            <Count label="sealed" value={result.capsules_sealed_without_aibom} />
            <Count label="invalid" value={result.capsules_invalid_aibom} />
          </div>

          {result.capsules_sealed_without_aibom > 0 && (
            <p className="text-[10px] text-[var(--color-text-faint)]">
              A sealed capsule without an AIBOM takes no new file: export its AI-BOM with{' '}
              <code className="font-mono">nova export-aibom &apos;&lt;capsule_dir&gt;&apos; --output &lt;path&gt;</code>.
              This count does not read files outside capsules.
            </p>
          )}

          {(result.capsules_left_out ?? 0) > 0 && (
            <p role="alert" className="text-[10px] text-[var(--color-status-failure)]">
              {result.capsules_left_out} folder(s) lost capsule.yaml or cannot be read. They are in the
              total and not covered.
            </p>
          )}

          {result.total_capsules > 0 && (
            <div className="space-y-1">
              <div className="h-2 rounded bg-[var(--color-bg-sunken)] overflow-hidden">
                <div
                  className="h-2 rounded transition-all"
                  style={{
                    width: `${(result.capsules_with_aibom / result.total_capsules) * 100}%`,
                    background: coverageColor,
                  }}
                />
              </div>
              <div className="flex justify-between text-[9px] text-[var(--color-text-faint)]">
                <span style={{ color: coverageColor }} className="font-semibold uppercase tracking-wider">
                  {result.coverage_status}
                </span>
                {/* Rounded down: 199 of 200 is not 100%. */}
                <span>{Math.floor((result.capsules_with_aibom * 100) / result.total_capsules)}% covered</span>
              </div>
            </div>
          )}

          <div className="text-[10px] space-y-0.5 text-[var(--color-text-faint)]">
            <div><span className="font-medium">Regulation:</span> {result.regulation}</div>
            <div><span className="font-medium">CRA deadline:</span> <span className="font-mono text-[var(--color-status-failure)]">{result.cra_deadline}</span></div>
            <div><span className="font-medium">Format:</span> {result.spec_version}</div>
          </div>

          <p className="text-[10px] font-mono text-[var(--color-text-faint)]">
            $ nova aibom status
          </p>
        </div>
      )}
    </section>
  );
}
