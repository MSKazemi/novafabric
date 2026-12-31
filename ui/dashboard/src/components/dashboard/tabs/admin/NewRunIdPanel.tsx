// New Run ID generator (cap-007, FR-27). Extracted verbatim from AdminTab.tsx
// (dashboard-modernization split).
import { useCallback, useState } from 'react';
import { clsx } from 'clsx';
import { api } from '../../../../lib/api';
import CopyButton from '../../../ui/CopyButton';
import { Panel, SectionHeading } from './helpers';
import { shellQuote } from '../../../../lib/shell';
import { ErrorBox } from '../../helpers';
import OperationStatus from '@/components/ui/OperationStatus';

export default function NewRunIdPanel() {
  const [runId, setRunId] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const generate = useCallback(async () => {
    setLoading(true);
    setErr(null);
    try {
      const r = await api.newRunId();
      setRunId(r.run_id);
    } catch (e) {
      setErr((e as Error).message);
    } finally {
      setLoading(false);
    }
  }, []);

  return (
    <Panel>
      <SectionHeading>New Run ID</SectionHeading>
      <div className="space-y-3">
        <p className="text-xs text-[var(--color-text-muted)]">
          Generate a fresh ULID to use as <code className="font-mono text-[10px]">NOVAFABRIC_GLOBAL_RUN_ID</code>.{' '}
          <code className="font-mono text-[10px]">nova capture</code> puts it on its{' '}
          <code className="font-mono text-[10px]">--emit-spool</code> events. It does not record it in the capsule.
        </p>
        <div className="flex items-center gap-2">
          <button
            onClick={generate}
            disabled={loading}
            className={clsx(
              'text-xs font-mono px-3 py-1.5 rounded border transition-colors',
              loading
                ? 'border-[var(--color-border)] text-[var(--color-text-faint)] cursor-not-allowed'
                : 'border-[var(--color-accent)] text-[var(--color-accent)] hover:bg-[var(--color-accent)] hover:text-[var(--color-accent-fg)]',
            )}
          >
            {loading ? 'generating…' : 'Generate'}
          </button>
          {runId && (
            <div className="flex items-center gap-1.5 flex-1 min-w-0">
              <code className="text-xs font-mono px-2 py-1 rounded bg-[var(--color-bg-sunken)] border border-[var(--color-border)] text-[var(--color-accent)] truncate">
                {runId}
              </code>
              <CopyButton text={runId} label="ID" />
              <CopyButton text={`NOVAFABRIC_GLOBAL_RUN_ID=${shellQuote(runId)} nova capture --emit-spool`} label="ENV" />
            </div>
          )}
        </div>
        <OperationStatus busy={loading} name="New run id" done={runId != null && !err} />
        {err && <ErrorBox size="compact" message={err} />}
      </div>
    </Panel>
  );
}
