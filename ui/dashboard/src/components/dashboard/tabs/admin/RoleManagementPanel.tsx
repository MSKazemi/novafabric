// Role management (v0.27.0). Extracted verbatim from AdminTab.tsx
// (dashboard-modernization split).
import { useState } from 'react';
import { api, type RolesListResult } from '../../../../lib/api';
import { Panel, RegistryDb, SectionHeading, WriteConfirmDialog } from './helpers';
import { FIELD_EDGE } from '../../../../lib/fieldClass';
import { novaCommand } from '../../../../lib/shell';
import { ErrorBox } from '../../helpers';
import OperationStatus from '@/components/ui/OperationStatus';

const ROLES = ['reader', 'writer', 'admin', 'auditor'] as const;
type RoleValue = (typeof ROLES)[number];

/** `nova server` reads role assignments only once a membership or service account exists. */
const WHEN_IN_FORCE =
  'An assignment gives access only on a nova server that uses workspaces or service accounts.';

function Name({ children }: { children: string }) {
  return <code className="font-mono text-[var(--color-text)]">{children}</code>;
}

export default function RoleManagementPanel({
  rolesData,
  onChanged,
}: {
  rolesData: RolesListResult | null;
  onChanged: () => void;
}) {
  const inputClass =
    `${FIELD_EDGE} w-full rounded bg-[var(--color-bg-sunken)] px-2.5 py-1.5 text-xs font-mono text-[var(--color-text)] focus:outline-none focus:ring-1 focus:ring-[var(--color-accent)]`;
  const labelClass = 'block text-[10px] font-mono text-[var(--color-text-faint)] mb-1';

  const [assignSubject, setAssignSubject] = useState('');
  const [assignRole, setAssignRole] = useState<RoleValue>('reader');
  const [assignMsg, setAssignMsg] = useState<string | null>(null);
  const [assignErr, setAssignErr] = useState<string | null>(null);
  const [assigning, setAssigning] = useState(false);

  const [revokeSubject, setRevokeSubject] = useState('');
  const [revokeRole, setRevokeRole] = useState<RoleValue>('reader');
  const [revokeMsg, setRevokeMsg] = useState<string | null>(null);
  const [revokeErr, setRevokeErr] = useState<string | null>(null);
  const [revoking, setRevoking] = useState(false);

  const [confirming, setConfirming] = useState<'assign' | 'revoke' | null>(null);
  const assignTo = assignSubject.trim();
  const revokeFrom = revokeSubject.trim();

  const askFirst = (what: 'assign' | 'revoke', subject: string) => (e: React.FormEvent) => {
    e.preventDefault();
    if (subject) setConfirming(what);
  };

  // The dialog closes when the request ends: until then the button it gives focus back to
  // is disabled, and focus would be lost.
  const handleAssign = async () => {
    setAssigning(true);
    setAssignMsg(null);
    setAssignErr(null);
    try {
      const r = await api.assignRole(assignTo, assignRole);
      setAssignMsg(`Assigned ${r.role} to ${r.subject}`);
      onChanged();
    } catch (err) {
      setAssignErr((err as Error).message);
    } finally {
      setAssigning(false);
      setConfirming(null);
    }
  };

  const handleRevoke = async () => {
    setRevoking(true);
    setRevokeMsg(null);
    setRevokeErr(null);
    try {
      const r = await api.revokeRole(revokeFrom, revokeRole);
      setRevokeMsg(`Revoked ${r.role} from ${r.subject}`);
      onChanged();
    } catch (err) {
      setRevokeErr((err as Error).message);
    } finally {
      setRevoking(false);
      setConfirming(null);
    }
  };

  return (
    <Panel>
      <SectionHeading>Role management</SectionHeading>
      {/* Null after a refused reload: the mode is then not known, so neither line is shown. */}
      {rolesData && !rolesData.server_mode && (
        <div className="flex items-start gap-2 mb-4">
          <span className="w-1.5 h-1.5 rounded-full bg-[var(--color-text-faint)] shrink-0 mt-1" aria-hidden="true" />
          <p className="text-xs text-[var(--color-text-muted)]">
            {rolesData.message ||
              'Role management requires server mode with OIDC configured (NOVA_OIDC_ISSUER, NOVA_OIDC_CLIENT_ID). In local mode, assignments are stored but the shared token is unconditionally admin.'}
          </p>
        </div>
      )}
      {rolesData?.server_mode && (
        <div className="flex items-center gap-2 mb-4">
          <span className="w-1.5 h-1.5 rounded-full bg-[var(--color-status-success)] shrink-0" aria-hidden="true" />
          <span className="text-xs text-[var(--color-status-success)]">OIDC configured — {rolesData.truncated
              ? `more than ${rolesData.roles.length.toLocaleString('en-US')} role(s) assigned, not all listed here`
              : `${rolesData.roles.length} role(s) assigned`}</span>
        </div>
      )}
      <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
        {/* Assign */}
        <form onSubmit={askFirst('assign', assignTo)} className="space-y-3">
          <p className="text-xs font-medium text-[var(--color-text)]">Assign role</p>
          <div>
            <label className={labelClass}>Subject (user / token fingerprint)</label>
            <input
              aria-label="Subject (user / token fingerprint) to assign"
              value={assignSubject}
              onChange={(e) => setAssignSubject(e.target.value)}
              placeholder="user@example.com"
              className={inputClass}
            />
          </div>
          <div>
            <label className={labelClass}>Role</label>
            <select
              aria-label="Role to assign"
              value={assignRole}
              onChange={(e) => setAssignRole(e.target.value as RoleValue)}
              className={inputClass}
            >
              {ROLES.map((r) => (
                <option key={r} value={r}>{r}</option>
              ))}
            </select>
          </div>
          <button
            type="submit"
            disabled={assigning || !assignTo}
            className="text-xs font-mono px-3 py-1.5 rounded border border-[var(--color-accent)] text-[var(--color-accent)] hover:bg-[var(--color-accent)] hover:text-[var(--color-accent-fg)] disabled:opacity-50 transition-colors"
          >
            {assigning ? 'Assigning…' : 'Assign'}
          </button>
          <OperationStatus busy={assigning} name="Role assignment" done={!assignErr} />
          {assignMsg && <p className="text-xs text-[var(--color-status-success)] font-mono">{assignMsg}</p>}
          {assignErr && <ErrorBox size="compact" message={assignErr} />}
        </form>

        {/* Revoke */}
        <form onSubmit={askFirst('revoke', revokeFrom)} className="space-y-3">
          <p className="text-xs font-medium text-[var(--color-text)]">Revoke role</p>
          <div>
            <label className={labelClass}>Subject (user / token fingerprint)</label>
            <input
              aria-label="Subject (user / token fingerprint) to revoke"
              value={revokeSubject}
              onChange={(e) => setRevokeSubject(e.target.value)}
              placeholder="user@example.com"
              className={inputClass}
            />
          </div>
          <div>
            <label className={labelClass}>Role</label>
            <select
              aria-label="Role to revoke"
              value={revokeRole}
              onChange={(e) => setRevokeRole(e.target.value as RoleValue)}
              className={inputClass}
            >
              {ROLES.map((r) => (
                <option key={r} value={r}>{r}</option>
              ))}
            </select>
          </div>
          <button
            type="submit"
            disabled={revoking || !revokeFrom}
            className="text-xs font-mono px-3 py-1.5 rounded border border-[var(--color-status-failure)] text-[var(--color-status-failure)] hover:bg-[var(--color-status-failure)] hover:text-[var(--color-on-status)] disabled:opacity-50 transition-colors"
          >
            {revoking ? 'Revoking…' : 'Revoke'}
          </button>
          <OperationStatus busy={revoking} name="Role revocation" done={!revokeErr} />
          {revokeMsg && <p className="text-xs text-[var(--color-status-success)] font-mono">{revokeMsg}</p>}
          {revokeErr && <ErrorBox size="compact" message={revokeErr} />}
        </form>
      </div>
      {confirming === 'assign' && (
        <WriteConfirmDialog
          title="Assign role?"
          command={novaCommand('nova server assign-role', { args: [assignTo, assignRole] })}
          changes={
            <>
              <p><Name>{assignTo}</Name> gets the role <Name>{assignRole}</Name>.</p>
              <p>{WHEN_IN_FORCE}</p>
            </>
          }
          writtenTo={<p><RegistryDb what="The role assignments" /></p>}
          confirmLabel="Assign"
          pending={assigning}
          onConfirm={handleAssign}
          onCancel={() => setConfirming(null)}
        />
      )}
      {confirming === 'revoke' && (
        <WriteConfirmDialog
          title="Revoke role?"
          command={novaCommand('nova server revoke-role', { args: [revokeFrom, revokeRole] })}
          changes={
            <>
              <p>
                <Name>{revokeFrom}</Name> loses the role <Name>{revokeRole}</Name>. The access that this role
                gives them ends.
              </p>
              <p>Their other roles stay, and so does a role that their sign-in token carries.</p>
              <p>{WHEN_IN_FORCE}</p>
              {revokeRole === 'admin' && <p>The server refuses to remove the last admin.</p>}
            </>
          }
          writtenTo={<p><RegistryDb what="The role assignments" /></p>}
          confirmLabel="Revoke"
          tone="danger"
          pending={revoking}
          onConfirm={handleRevoke}
          onCancel={() => setConfirming(null)}
        />
      )}
    </Panel>
  );
}
