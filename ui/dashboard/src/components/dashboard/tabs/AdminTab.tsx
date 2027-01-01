/**
 * Admin tab — thin shell over the per-panel modules in `./admin/`.
 * The panels were extracted verbatim (behavior frozen); this file only owns
 * the tokens/roles load loop, the Session + Issued-tokens chrome, and the
 * render order. (DD-8 / v0.19.0)
 */
import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react';
import { api, type RolesListResult, type TokensListResult } from '../../../lib/api';
import { Loading } from '../helpers';
import {
  ApiKeysPanel,
  DatabaseOpsPanel,
  DoctorPanel,
  FlushJwksCachePanel,
  IngestCapsulePanel,
  IssueTokenDialog,
  NewRunIdPanel,
  Panel,
  RoleManagementPanel,
  SectionHeading,
  TokenRow,
} from './admin';
import ActionGateNote, { useActionAvailability } from '../../ui/ActionGateNote';
import LoadError from '../../ui/LoadError';
import { FEATURE_CAPABILITY } from '../../../lib/featureGate';
import { readFailureText } from '../../../lib/capabilityState';
import { isRefusal } from '../../../lib/freshness';
import { useLayout } from '../../../lib/layout';
import EmptyState from '../../ui/EmptyState';
import PartNotice from '../../ui/PartNotice';

const GROUPS = ['Access', 'Diagnostics', 'Maintenance'] as const;
const groupId = (name: string) => `admin-${name.toLowerCase()}`;

/** A named group in the five-area layout; in the classic layout its panels as they were. */
function Group({ name, grouped, children }: { name: (typeof GROUPS)[number]; grouped: boolean; children: ReactNode }) {
  if (!grouped) return <>{children}</>;
  return (
    <section aria-labelledby={groupId(name)} className="space-y-6">
      <h3 id={groupId(name)} tabIndex={-1} className="text-xs font-semibold text-[var(--color-text)] scroll-mt-4">
        {name}
      </h3>
      {children}
    </section>
  );
}

export default function AdminTab({ serverReachable = true }: { serverReachable?: boolean } = {}) {
  const [tokensData, setTokensData] = useState<TokensListResult | null>(null);
  const [rolesData, setRolesData] = useState<RolesListResult | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [showIssueDialog, setShowIssueDialog] = useState(false);
  const intervalRef = useRef<ReturnType<typeof setInterval> | null>(null);
  const issueGate = useActionAvailability(FEATURE_CAPABILITY.issueToken);
  const grouped = useLayout() === 'areas';

  // Set by the first good load: after it the tab stays mounted whatever a reload answers.
  const [opened, setOpened] = useState(false);
  // Counts the refusals: an answer to a request sent before one must not bring the tokens back.
  const refusals = useRef(0);

  const load = useCallback(async () => {
    const sentAt = refusals.current;
    try {
      const [tokens, roles] = await Promise.all([api.listTokens(), api.listRoles()]);
      if (sentAt !== refusals.current) return;
      setTokensData(tokens);
      setRolesData(roles);
      setOpened(true);
      setError(null);
    } catch (e) {
      if (sentAt !== refusals.current) return;
      if (isRefusal(e)) {
        refusals.current++;
        setTokensData(null);
        setRolesData(null);
      }
      setError(readFailureText(e));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    load();
    intervalRef.current = setInterval(load, 30_000);
    return () => {
      if (intervalRef.current) clearInterval(intervalRef.current);
    };
  }, [load]);

  const handleRevoked = useCallback(() => {
    load();
  }, [load]);

  const handleIssued = useCallback(() => {
    load();
  }, [load]);

  if (loading) return <Loading />;
  // Only a failed FIRST load replaces the tab. A failed reload (the 30 s poll, or the
  // reload after issuing or revoking a token) must not unmount the tab: that closed the
  // issue dialog showing the one-time token value, so a token that WAS issued was lost
  // and looked failed, inviting a second one. A refused reload removes what was read, not the tab.
  if (error && !opened) return <LoadError variant="bordered" what="tokens and roles" error={error} onRetry={load} />;

  return (
    <div className="space-y-6 max-w-3xl">
      <div>
        <h2 className="text-sm font-semibold text-[var(--color-text)] mb-0.5">Admin Panel</h2>
        <p className="text-xs text-[var(--color-text-muted)]">
          Token and role management for this NovaFabric server session.
        </p>
      </div>

      {error && (
        <LoadError
          stale={tokensData !== null}
          variant="bordered"
          what="tokens and roles"
          error={error}
          note={tokensData && 'The tokens and roles below are from the last successful load and may not be current.'}
          onRetry={() => void load()}
        />
      )}

      {grouped && (
        <nav aria-label="Admin sections" className="flex gap-4 text-xs">
          {GROUPS.map((name) => (
            <a key={name} href={`#${groupId(name)}`} className="text-[var(--color-accent)] underline">
              {name}
            </a>
          ))}
        </nav>
      )}

      <Group name="Access" grouped={grouped}>
      {tokensData && (<>
      {/* Session info */}
      <Panel>
        <SectionHeading>Session</SectionHeading>
        <div className="flex items-center gap-3">
          <span className="text-xs text-[var(--color-text-muted)]">Current session token fingerprint:</span>
          <code className="font-mono text-xs px-2 py-0.5 rounded bg-[var(--color-bg-sunken)] border border-[var(--color-border)] text-[var(--color-text)]">
            {tokensData.session_token_fingerprint}
          </code>
        </div>
      </Panel>

      {/* Issued tokens */}
      <Panel>
        <div className="flex items-center justify-between mb-3">
          <SectionHeading>Issued tokens</SectionHeading>
          <button
            onClick={() => setShowIssueDialog(true)}
            disabled={!issueGate.enabled}
            className="text-[10px] font-mono px-2.5 py-1 rounded border border-[var(--color-accent)] text-[var(--color-accent)] hover:bg-[color-mix(in_oklab,var(--color-accent)_10%,transparent)] disabled:opacity-40 disabled:cursor-not-allowed transition-colors"
          >
            + issue token
          </button>
        </div>
        <ActionGateNote availability={issueGate} />

        {tokensData.truncated && (
          <PartNotice testId="tokens-part" shown={`Showing the newest ${tokensData.tokens.length.toLocaleString('en-US')} tokens.`}>
            Older tokens are not listed here and may still be valid.
          </PartNotice>
        )}

        {tokensData.tokens.length === 0 ? (
          <EmptyState variant="inline" message="No tokens issued yet." hint="Use the button above to issue a new local session token." />
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-xs">
              <thead>
                <tr className="text-[10px] uppercase tracking-wider text-[var(--color-text-faint)]">
                  <th className="px-3 py-2 text-left font-medium">Label</th>
                  <th className="px-3 py-2 text-left font-medium">Fingerprint</th>
                  <th className="px-3 py-2 text-left font-medium">Created</th>
                  <th className="px-3 py-2 text-left font-medium">Status</th>
                  <th className="px-3 py-2 text-left font-medium">Action</th>
                </tr>
              </thead>
              <tbody>
                {tokensData.tokens.map((t) => (
                  <TokenRow key={t.fingerprint} token={t} onRevoked={handleRevoked} />
                ))}
              </tbody>
            </table>
          </div>
        )}
        <p className="mt-3 text-[10px] font-mono text-[var(--color-text-faint)]">
          Auto-refreshes every 30 seconds. Only a SHA-256 digest of each token is stored, in{' '}
          <code>$NOVAFABRIC_HOME/tokens.jsonl</code> — the value is shown once at issuance and cannot be recovered.
        </p>
      </Panel>
      </>)}

      {/* API keys (ADR-0193, read-only view) */}
      <ApiKeysPanel />

      {/* Role management */}
      <RoleManagementPanel rolesData={rolesData} onChanged={load} />

      {/* OIDC Configuration */}
      <FlushJwksCachePanel />

      </Group>

      <Group name="Diagnostics" grouped={grouped}>
      {/* New Run ID */}
      <NewRunIdPanel />

      {/* System diagnostics */}
      <DoctorPanel serverReachable={serverReachable} />

      </Group>

      <Group name="Maintenance" grouped={grouped}>
      {/* Reindex capsules */}
      <IngestCapsulePanel />

      {/* Database operations */}
      <DatabaseOpsPanel />
      </Group>

      {showIssueDialog && (
        <IssueTokenDialog
          onClose={() => setShowIssueDialog(false)}
          onIssued={handleIssued}
        />
      )}
    </div>
  );
}
