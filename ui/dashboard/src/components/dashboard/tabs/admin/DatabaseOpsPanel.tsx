// Database operations — Alembic upgrade, migrate-to-postgres references, and
// capsule format migration (v0.27.0). Extracted verbatim from AdminTab.tsx
// (dashboard-modernization split).
import { useCallback, useState } from 'react';
import { clsx } from 'clsx';
import { api } from '../../../../lib/api';
import { CliRefRow, Panel, SectionHeading, WriteConfirmDialog } from './helpers';
import { DB_UPGRADE_REASON } from '../../../../lib/commandOnly';
import { FIELD_EDGE } from '../../../../lib/fieldClass';
import { novaCommand } from '../../../../lib/shell';
import { ErrorBox } from '../../helpers';
import OperationStatus from '@/components/ui/OperationStatus';

// `POST /api/db/upgrade` always answers 501, so this offers the command, not a button.
function DbUpgradeSection() {
  return (
    <div className="space-y-2">
      <p className="text-xs font-medium text-[var(--color-text)]">Alembic schema upgrade</p>
      <p className="text-[10px] text-[var(--color-text-faint)]">{DB_UPGRADE_REASON}</p>
      <CliRefRow cmd="nova db upgrade" label="Run on the server host" />
    </div>
  );
}

const isFullPath = (path: string) => path.startsWith('/');

/** Where the server puts the copy: it resolves a relative output under its exports folder. */
function serverOutput(output: string): string {
  return isFullPath(output) || output.startsWith('~') ? output : `$NOVAFABRIC_HOME/exports/${output}`;
}

function CapsuleMigrateSection() {
  const inputClass =
    `${FIELD_EDGE} w-full rounded bg-[var(--color-bg-sunken)] px-2.5 py-1.5 text-xs font-mono text-[var(--color-text)] focus:outline-none focus:ring-1 focus:ring-[var(--color-accent)]`;
  const labelClass = 'block text-[10px] font-mono text-[var(--color-text-faint)] mb-1';

  const [source, setSource] = useState('');
  const [output, setOutput] = useState('');
  const [result, setResult] = useState<{
    ok: boolean;
    source: string;
    output: string;
    files_migrated?: number;
    files_updated?: string[];
    lineage_edge_id?: string;
    note: string;
  } | null>(null);
  const [loading, setLoading] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [confirming, setConfirming] = useState(false);
  const from = source.trim();
  const to = output.trim();

  const askFirst = (e: React.FormEvent) => {
    e.preventDefault();
    if (from && to) setConfirming(true);
  };

  // The dialog closes when the request ends: until then the button it gives focus back to
  // is disabled, and focus would be lost.
  const handleMigrate = useCallback(async () => {
    setLoading(true);
    setErr(null);
    setResult(null);
    try {
      const r = await api.capsuleMigrate(from, to);
      setResult(r);
    } catch (e) {
      setErr((e as Error).message);
    } finally {
      setLoading(false);
      setConfirming(false);
    }
  }, [from, to]);

  return (
    <div className="space-y-3">
      <p className="text-xs font-medium text-[var(--color-text)]">Capsule format migration</p>
      <p className="text-[10px] text-[var(--color-text-faint)]">
        Convert a v0.1.x capsule directory to v1.0.0 format (ADR-0034 §6).
        The source directory is never modified — output is written to a new path.
      </p>
      <form onSubmit={askFirst} className="space-y-3">
        <div>
          <label className={labelClass}>Source path (v0.1.x capsule directory)</label>
          <input
            aria-label="Source path (v0.1.x capsule directory)"
            value={source}
            onChange={(e) => setSource(e.target.value)}
            placeholder="/path/to/capsule-v01x"
            className={inputClass}
          />
        </div>
        <div>
          <label className={labelClass}>Output path (must not already exist)</label>
          <input
            aria-label="Output path (must not already exist)"
            value={output}
            onChange={(e) => setOutput(e.target.value)}
            placeholder="/path/to/capsule-v100"
            className={inputClass}
          />
        </div>
        <button
          type="submit"
          disabled={loading || !from || !to}
          className="text-xs font-mono px-3 py-1.5 rounded border border-[var(--color-accent)] text-[var(--color-accent)] hover:bg-[color-mix(in_oklab,var(--color-accent)_10%,transparent)] disabled:opacity-50 transition-colors"
        >
          {loading ? 'Migrating…' : 'Migrate capsule'}
        </button>
        <OperationStatus busy={loading} name="Capsule migration" done={result && !err ? result.ok || 'The capsule was not migrated.' : null} />
      </form>
      {confirming && (
        <WriteConfirmDialog
          title="Migrate capsule?"
          command={novaCommand('nova migrate', { args: [from], options: [['--output', to]] })}
          changes={
            <>
              <p>
                <code className="font-mono">{from}</code> is copied and the copy is converted to the v1.0.0
                format. The source is not modified.
              </p>
              <p>If the source is sealed, its seal does not cover the copy.</p>
            </>
          }
          writtenTo={
            <>
              <p><code className="font-mono">{serverOutput(to)}</code></p>
              <p>
                The server writes only under its exports and evidence folders, or a folder allowed in{' '}
                <code className="font-mono">NOVAFABRIC_SERVE_PATH_ROOTS</code>, and refuses a path that already exists.
              </p>
              {!(isFullPath(from) && isFullPath(to)) && (
                <p>
                  A path that does not start with / belongs to the server&apos;s own folders, not to the folder you
                  are in: use full paths in a terminal.
                </p>
              )}
            </>
          }
          confirmLabel="Migrate capsule"
          pending={loading}
          onConfirm={handleMigrate}
          onCancel={() => setConfirming(false)}
        />
      )}
      {result && (
        <div className={clsx(
          'rounded border px-3 py-2 text-[10px] font-mono space-y-1',
          result.ok
            ? 'border-[color-mix(in_oklab,var(--color-status-success)_30%,transparent)] bg-[color-mix(in_oklab,var(--color-status-success)_8%,transparent)] text-[var(--color-status-success)]'
            : 'border-[color-mix(in_oklab,var(--color-status-failure)_30%,transparent)] bg-[color-mix(in_oklab,var(--color-status-failure)_8%,transparent)] text-[var(--color-status-failure)]',
        )}>
          <p>{result.note}</p>
          {result.ok && result.files_migrated !== undefined && (
            <p className="text-[var(--color-text-muted)]">Files updated: {result.files_migrated}</p>
          )}
          {result.ok && result.lineage_edge_id && (
            <p className="text-[var(--color-text-muted)]">Lineage edge: {result.lineage_edge_id}</p>
          )}
        </div>
      )}
      {err && <ErrorBox size="compact" message={err} />}
      <CliRefRow cmd="nova migrate '<source>' --output <output>" label="CLI reference" />
    </div>
  );
}

export default function DatabaseOpsPanel() {
  return (
    <Panel>
      <SectionHeading>Database operations</SectionHeading>
      <div className="space-y-6">
        {/* Interactive: DB upgrade */}
        <DbUpgradeSection />

        {/* CLI-only: migrate-to-postgres */}
        <div className="space-y-2">
          <p className="text-xs font-medium text-[var(--color-text)]">Migrate SQLite → Postgres</p>
          <p className="text-[10px] text-[var(--color-text-faint)]">
            One-time idempotent migration.
          </p>
          <CliRefRow cmd="nova db migrate-to-postgres --source metadata.db --target postgresql://user:pass@host:5432/nova" label="CLI reference" />
        </div>

        {/* CLI-only: rebuild metadata DB */}
        <div className="space-y-2">
          <p className="text-xs font-medium text-[var(--color-text)]">Rebuild metadata DB</p>
          <p className="text-[10px] text-[var(--color-text-faint)]">
            Disaster-recovery path — rebuild the metadata DB from the manifest chain log.
            Completes in minutes, not hours (AC-1, BQ-013).
          </p>
          <CliRefRow cmd="nova rebuild-metadata-db" label="CLI reference" />
        </div>

        {/* Interactive: Capsule format migration */}
        <CapsuleMigrateSection />
      </div>
    </Panel>
  );
}
