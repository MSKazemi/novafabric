// API keys read-only view (ADR-0193). Extracted verbatim from AdminTab.tsx
// (dashboard-modernization split).
import { useCallback, useEffect, useState } from 'react';
import { api, type AdminApiKeysResult, type ApiKeyRow } from '../../../../lib/api';
import { Panel, SectionHeading } from './helpers';
import LoadError from '../../../ui/LoadError';
import PartNotice from '../../../ui/PartNotice';

// Decision A36: an unreadable key store answers 200 with `keys: null`,
// `total: null` and an `error` naming it. Widened here, where it is rendered,
// so a null list can never be shown as "No API keys".
type ApiKeysResponse = Omit<AdminApiKeysResult, 'keys' | 'total'> & {
  keys: ApiKeyRow[] | null;
  total: number | null;
  error?: string | null;
};

function ApiKeyStatusBadge({ status }: { status: ApiKeyRow['status'] }) {
  const cls =
    status === 'active'
      ? 'text-[var(--color-status-success)]'
      : status === 'expired'
        ? 'text-[var(--color-status-pending)]'
        : 'text-[var(--color-text-faint)]';
  return <span className={`font-mono text-[10px] ${cls}`}>{status}</span>;
}

export default function ApiKeysPanel() {
  const [keys, setKeys] = useState<ApiKeyRow[] | null>(null);
  // Set when the server left keys out: how many there are in all.
  const [cutFrom, setCutFrom] = useState<number | null>(null);
  const [err, setErr] = useState<string | null>(null);

  const load = useCallback(async () => {
    setErr(null);
    setCutFrom(null);
    try {
      const r: ApiKeysResponse = await api.adminApiKeys();
      if (r.keys === null || r.keys === undefined) {
        // Unread is not empty: show the server's reason, never "No API keys".
        setKeys(null);
        setErr(r.error || 'key store unreadable');
        return;
      }
      setKeys(r.keys);
      setCutFrom(r.truncated ? r.total : null);
    } catch (e) {
      setErr((e as Error).message);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  return (
    <Panel>
      <SectionHeading>API keys</SectionHeading>
      <p className="text-xs text-[var(--color-text-muted)] mb-3">
        Read-only view of server API keys (ADR-0193). Keys are created, rotated, and revoked with{' '}
        <code className="font-mono text-[10px]">nova server api-key</code> or the{' '}
        <code className="font-mono text-[10px]">/v0/api-keys</code> resource — secrets are shown once
        at creation and never displayed here.
      </p>
      {err && <LoadError what="the API keys" error={err} />}
      {keys && keys.length === 0 && (
        <p className="text-xs text-[var(--color-text-faint)] py-2">
          No API keys. Create one with <code className="font-mono text-[10px]">nova server api-key create</code>.
        </p>
      )}
      {keys && cutFrom !== null && (
        <PartNotice testId="api-keys-part" shown={`Showing ${keys.length.toLocaleString('en-US')} of ${cutFrom.toLocaleString('en-US')} keys.`}>
          <code className="font-mono">nova server api-key list</code> lists all of them.
        </PartNotice>
      )}
      {keys && keys.length > 0 && (
        <div className="overflow-x-auto">
          <table className="w-full text-xs">
            <thead>
              <tr className="text-[10px] uppercase tracking-wider text-[var(--color-text-faint)]">
                <th className="px-3 py-2 text-left font-medium">Key ID</th>
                <th className="px-3 py-2 text-left font-medium">Owner</th>
                <th className="px-3 py-2 text-left font-medium">Roles</th>
                <th className="px-3 py-2 text-left font-medium">Workspace</th>
                <th className="px-3 py-2 text-left font-medium">Last used</th>
                <th className="px-3 py-2 text-left font-medium">Status</th>
              </tr>
            </thead>
            <tbody>
              {keys.map((k) => (
                <tr key={k.key_id} className="border-b border-[var(--color-border)] last:border-b-0">
                  <td className="px-3 py-1.5 font-mono text-[11px] text-[var(--color-text)]">{k.key_id}</td>
                  <td className="px-3 py-1.5 text-[var(--color-text-muted)]">{k.owner}</td>
                  <td className="px-3 py-1.5 font-mono text-[10px] text-[var(--color-text-muted)]">{k.roles.join(', ')}</td>
                  <td className="px-3 py-1.5 text-[var(--color-text-faint)]">{k.workspace ?? '—'}</td>
                  <td className="px-3 py-1.5 font-mono text-[10px] text-[var(--color-text-faint)]">{k.last_used_at ?? 'never'}</td>
                  <td className="px-3 py-1.5"><ApiKeyStatusBadge status={k.status} /></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Panel>
  );
}
