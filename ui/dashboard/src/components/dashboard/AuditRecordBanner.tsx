/** The console's one warning for a request whose audit record was not written (lib/sendRequest.ts). */
import { useSyncExternalStore } from 'react';
import { dismissLostRecords, lostRecords, watchLostRecords } from '../../lib/sendRequest';
import Button from '../ui/primitives/Button';

export default function AuditRecordBanner() {
  const lost = useSyncExternalStore(watchLostRecords, lostRecords, lostRecords);
  if (lost.length === 0) return null;
  const requests = lost.map((l) => (l.times > 1 ? `${l.request} (${l.times} times)` : l.request)).join(', ');
  return (
    <div
      role="alert"
      className="fixed top-3 left-1/2 -translate-x-1/2 z-50 w-[min(42rem,calc(100%-1.5rem))] max-h-[40vh] overflow-y-auto flex items-start gap-3 rounded-lg border border-[var(--color-status-failure)] bg-[var(--color-bg-raised)] px-4 py-3 shadow-xl text-xs text-[var(--color-text)]"
    >
      <p className="min-w-0 break-words">
        <strong className="text-[var(--color-status-failure)]">The audit record was not written for {requests}.</strong>{' '}
        What the server did stands, but its audit log does not show it. Do not repeat an action
        that went through. Check that the log can be written.
      </p>
      <Button size="sm" variant="ghost" onClick={dismissLostRecords} aria-label="Dismiss the audit warning">Dismiss</Button>
    </div>
  );
}
