// OIDC JWKS cache flush (v0.27.0). `nova serve` validates no OIDC token, so it has
// no cache to flush: the panel gives the command for `nova server` instead.
import { CliRefRow, Panel, SectionHeading } from './helpers';
import { JWKS_FLUSH_REASON } from '../../../../lib/commandOnly';

export default function FlushJwksCachePanel() {
  return (
    <Panel>
      <SectionHeading>OIDC Configuration</SectionHeading>
      <div className="space-y-3">
        <div>
          <p className="text-xs font-medium text-[var(--color-text)] mb-0.5">Flush JWKS Cache</p>
          <p className="text-xs text-[var(--color-text-muted)]">{JWKS_FLUSH_REASON}</p>
        </div>
        <CliRefRow cmd="nova server flush-jwks-cache --server <url>" label="Run against nova server" />
      </div>
    </Panel>
  );
}
