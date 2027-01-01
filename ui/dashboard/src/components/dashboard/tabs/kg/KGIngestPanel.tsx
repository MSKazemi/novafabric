// Ingest a capsule into the KG (nova kg ingest). Extracted verbatim from
// KGTab.tsx (dashboard-modernization split).
import { useCallback, useState } from 'react';
import { clsx } from 'clsx';
import { api } from '../../../../lib/api';
import { SuggestInput } from '../../../ui/SuggestInput';
import { FIELD_EDGE } from '../../../../lib/fieldClass';
import ActionGateNote, { useActionAvailability } from '../../../ui/ActionGateNote';
import { FEATURE_CAPABILITY } from '../../../../lib/featureGate';
import OperationStatus from '@/components/ui/OperationStatus';
import CliEquivalent from '@/components/ui/CliEquivalent';
import { novaCommand, pathWord } from '@/lib/shell';
import { SERVER_GRAPH, SERVER_STORE_NOTE } from './serverStores';

export default function KGIngestPanel({ capsuleDirs }: { capsuleDirs: string[] }) {
  const [capsulePath, setCapsulePath] = useState('');
  const [loading, setLoading] = useState(false);
  const gate = useActionAvailability(FEATURE_CAPABILITY.kgIngest);
  const [result, setResult] = useState<{ ok: boolean; ingested?: number; written?: number; skipped?: number; novaseal_verified?: boolean; note?: string; error?: string } | null>(null);

  const inputClass = `${FIELD_EDGE} w-full text-xs rounded bg-[var(--color-bg-sunken)] px-2 py-1.5 font-mono focus:outline-none`;

  // The field also takes a run id, which the command does not: it wants the directory.
  const typed = capsulePath.trim();
  const command = novaCommand('nova kg ingest', {
    args: [pathWord(typed.includes('/') ? typed : '', 'capsule_to_ingest')],
    options: [['--path', SERVER_GRAPH]],
  });

  const handleIngest = useCallback(async () => {
    if (!capsulePath.trim()) return;
    setLoading(true);
    setResult(null);
    try {
      const r = await api.kgIngest(capsulePath.trim());
      setResult(r);
    } catch (e) {
      setResult({ ok: false, error: (e as Error).message });
    } finally {
      setLoading(false);
    }
  }, [capsulePath]);

  return (
    <section className="rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-raised)] p-4 space-y-3">
      <div>
        <h3 className="text-xs font-semibold text-[var(--color-text)]">Ingest Capsule into KG</h3>
        <p className="text-[10px] text-[var(--color-text-faint)] mt-0.5">
          nova kg ingest — reads model-calls.jsonl + tool-calls.jsonl from a capsule directory
        </p>
      </div>

      <div className="space-y-2">
        <div className="space-y-1">
          <label className="text-[10px] font-mono uppercase tracking-wider text-[var(--color-text-faint)]">Capsule path</label>
          <SuggestInput
            aria-label="Capsule path"
            value={capsulePath}
            onChange={setCapsulePath}
            suggestions={capsuleDirs}
            placeholder="/data/nova/capsules/01KRK8H9... or run_id"
            className={inputClass}
            onEnter={gate.enabled ? handleIngest : undefined}
          />
        </div>
        <p className="text-[10px] text-[var(--color-text-faint)]">
          Events are marked NovaSeal-verified only when the capsule's own seal verifies; the server
          reads that from the seal, and the browser cannot assert it. The command line below does not
          read the seal, so it marks nothing verified.
        </p>
      </div>

      <button
        onClick={handleIngest}
        disabled={loading || !capsulePath.trim() || !gate.enabled}
        className={clsx(
          'text-xs font-mono px-4 py-1.5 rounded border transition-colors',
          loading || !capsulePath.trim() || !gate.enabled
            ? 'border-[var(--color-border)] text-[var(--color-text-faint)] cursor-not-allowed'
            : 'border-[var(--color-accent)] text-[var(--color-accent)] hover:bg-[var(--color-accent)] hover:text-[var(--color-accent-fg)]',
        )}
      >
        {loading ? 'ingesting…' : 'Ingest'}
      </button>
      <ActionGateNote availability={gate} />
      <CliEquivalent command={command} note={SERVER_STORE_NOTE} />

      <OperationStatus busy={loading} name="Ingest" done={result ? result.ok || 'Ingest failed.' : null} />
      {result && (
        <div className={clsx(
          'rounded px-3 py-2 text-xs font-mono',
          result.ok
            ? 'bg-[color-mix(in_oklab,var(--color-status-success)_8%,transparent)] border border-[color-mix(in_oklab,var(--color-status-success)_25%,transparent)]'
            : 'bg-[color-mix(in_oklab,var(--color-status-failure)_8%,transparent)] border border-[color-mix(in_oklab,var(--color-status-failure)_25%,transparent)]',
        )}>
          {result.ok
            ? (
              <span className="text-[var(--color-status-success)]">
                ✓ Ingested {result.ingested} events → wrote {result.written} KG edges{result.skipped ? ` (${result.skipped} skipped)` : ''}
                {' · '}{result.novaseal_verified ? 'NovaSeal-verified' : 'not NovaSeal-verified'}
                {result.note ? ` — ${result.note}` : ''}
              </span>
            )
            : <span className="text-[var(--color-status-failure)]">✗ {result.error}</span>
          }
        </div>
      )}
    </section>
  );
}
