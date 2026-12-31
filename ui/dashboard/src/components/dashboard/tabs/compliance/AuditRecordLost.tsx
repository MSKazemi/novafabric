/**
 * An erasure can be answered `audit_recorded: false`, on a refusal too: the action
 * stands and its audit record is missing. That is said, never left to the server log.
 */
import { ServeApiError } from '../../../../lib/api';

/** True when an answer, or the refusal that was thrown, says its audit record was not written. */
export function auditRecordLost(from: unknown): boolean {
  const body = from instanceof ServeApiError ? from.body : from;
  return (body as { audit_recorded?: unknown } | null | undefined)?.audit_recorded === false;
}

export default function AuditRecordLost({ children }: { children: string | null }) {
  if (children === null) return null;
  return (
    <p role="alert" className="text-xs text-[var(--color-status-failure)] bg-[color-mix(in_oklab,var(--color-status-failure)_8%,transparent)] border border-[color-mix(in_oklab,var(--color-status-failure)_25%,transparent)] rounded px-3 py-2">
      {children}
    </p>
  );
}
