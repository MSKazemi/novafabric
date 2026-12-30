// Reindex capsules (nova ingest-capsule, v0.46.0). Extracted verbatim from
// AdminTab.tsx (dashboard-modernization split).
import { useCallback, useState } from 'react';
import { api } from '../../../../lib/api';
import { CliRefRow, Panel, RegistryDb, SectionHeading, WriteConfirmDialog } from './helpers';
import { FIELD_EDGE } from '../../../../lib/fieldClass';
import { novaCommand } from '../../../../lib/shell';
import { ErrorBox } from '../../helpers';
import OperationStatus from '@/components/ui/OperationStatus';

export default function IngestCapsulePanel() {
  const inputClass =
    `${FIELD_EDGE} w-full rounded bg-[var(--color-bg-sunken)] px-2.5 py-1.5 text-xs font-mono text-[var(--color-text)] focus:outline-none focus:ring-1 focus:ring-[var(--color-accent)] disabled:opacity-50`;
  const labelClass = 'block text-[10px] font-mono text-[var(--color-text-faint)] mb-1';

  const [runId, setRunId] = useState('');
  const [allMode, setAllMode] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const [confirming, setConfirming] = useState(false);
  const id = runId.trim();

  const askFirst = (e: React.FormEvent) => {
    e.preventDefault();
    if (allMode || id) setConfirming(true);
  };

  // The dialog closes when the request ends: until then the button it gives focus back to
  // is disabled, and focus would be lost.
  const handleIngest = useCallback(async () => {
    setLoading(true);
    setErr(null);
    setMsg(null);
    try {
      const r = await api.ingestCapsule(allMode ? { all: true } : { run_id: id });
      if (allMode) {
        setMsg(`indexed ${r.indexed ?? 0} capsule(s)`);
      } else {
        setMsg(`run ${id} indexed ${r.is_new ? '(new)' : '(updated)'}`);
      }
    } catch (e) {
      setErr((e as Error).message);
    } finally {
      setLoading(false);
      setConfirming(false);
    }
  }, [allMode, id]);

  return (
    <Panel>
      <SectionHeading>Reindex Capsules</SectionHeading>
      <div className="space-y-3">
        <p className="text-xs text-[var(--color-text-muted)]">
          Index capsule files into the runs metadata store — <code className="font-mono text-[10px]">nova ingest-capsule</code>
        </p>
        <form onSubmit={askFirst} className="space-y-3">
          <div>
            <label className={labelClass}>Run ID</label>
            <input
              aria-label="Run ID"
              value={runId}
              onChange={(e) => setRunId(e.target.value)}
              placeholder="01JXYZ…"
              disabled={allMode}
              className={inputClass}
            />
          </div>
          <label className="flex items-center gap-2 text-xs text-[var(--color-text-muted)]">
            <input
              type="checkbox"
              checked={allMode}
              onChange={(e) => setAllMode(e.target.checked)}
              className="accent-[var(--color-accent)]"
            />
            Re-index all
          </label>
          <button
            type="submit"
            disabled={loading || (!allMode && !id)}
            className="text-xs font-mono px-3 py-1.5 rounded border border-[var(--color-accent)] text-[var(--color-accent)] hover:bg-[var(--color-accent)] hover:text-[var(--color-accent-fg)] disabled:opacity-50 transition-colors"
          >
            {loading ? 'Ingesting…' : 'Ingest'}
          </button>
          <OperationStatus busy={loading} name="Capsule indexing" done={msg} />
        </form>
        {confirming && (
          <WriteConfirmDialog
            title={allMode ? 'Ingest all runs?' : 'Ingest run?'}
            command={novaCommand('nova ingest-capsule', allMode ? { options: ['--all'] } : { args: [id] })}
            changes={
              <>
                {allMode ? (
                  <p>The server reads every capsule in its capsule folder and adds or updates its row in the runs index.</p>
                ) : (
                  <p>
                    The row of run <code className="font-mono">{id}</code> in the runs index is added, or updated from
                    its capsule.
                  </p>
                )}
                <p>Capsule files are not changed.</p>
              </>
            }
            writtenTo={<p><RegistryDb what="The runs index" /></p>}
            confirmLabel="Ingest"
            pending={loading}
            onConfirm={handleIngest}
            onCancel={() => setConfirming(false)}
          />
        )}
        {msg && <p className="text-xs text-[var(--color-status-success)] font-mono">{msg}</p>}
        {err && <ErrorBox size="compact" message={err} />}
        <CliRefRow cmd="nova ingest-capsule <run_id>" label="CLI reference" />
        <CliRefRow cmd="nova ingest-capsule --all" label="CLI reference, all runs" />
      </div>
    </Panel>
  );
}
