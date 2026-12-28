import type { ErasureRequestRow, ErasureStatus } from '../../../../lib/api';
import NotErasedNotice, { KEY_TEXT_MAY_REMAIN, keyCopiesText, unreadableKeysText } from '../../../ui/NotErasedNotice';
import PartNotice from '../../../ui/PartNotice';

/** What `GET /api/compliance/erasure/status` lists when it is asked for no number of rows. */
const SERVER_PAGE = 200;

const text = (value: unknown) => (typeof value === 'string' && value ? value : null);

/** The number of further keys that stay after an erasure, from an answer or a stored receipt. */
export function unreadableKeysIn(from: Record<string, unknown> | null | undefined): number {
  const n = from?.unreadable_keys;
  return typeof n === 'number' && n > 0 ? n : 0;
}

/** What a state says about the data, and what it does not say. */
function meaning(r: ErasureRequestRow): string {
  switch (r.state) {
    case 'COMPLETED':
      return 'The data key was destroyed.';
    case 'DEFERRED': {
      // The reason says whether the date is the end of the window or what has to be repaired
      // first, so it is preferred over the date alone.
      const why = text(r.receipt?.reason);
      if (why) return `Not erased: the key is kept. ${why}`;
      const until = text(r.receipt?.earliest_erasure_at);
      return `Not erased: the retention window keeps the key${until ? ` until ${until}` : ''}.`;
    }
    case 'HELD':
      return `Not erased: ${text(r.receipt?.reason) ?? 'an active legal hold keeps the key'}.`;
    case 'FAILED':
      return `The erasure did not complete: ${[r.error_class, r.error_detail].filter(Boolean).join(': ') || 'no reason was recorded'}.`;
    case 'PENDING':
      return 'Not finished: no result is recorded yet.';
    case 'UNKNOWN':
      return 'This record cannot be read. The request may be in any state, so it does not show that anything was erased or kept.';
    default:
      return 'This console does not know this state, so it does not say what became of the data.';
  }
}

function tone(r: ErasureRequestRow, partial: boolean): string {
  if (r.state === 'COMPLETED' && !partial) return 'text-[var(--color-status-success)]';
  if (r.state === 'FAILED') return 'text-[var(--color-status-failure)]';
  return 'text-[var(--color-status-warning)]';
}

function Request({ r, partial }: { r: ErasureRequestRow; partial: boolean }) {
  const keysLeft = unreadableKeysIn(r.receipt);
  const textLeft = r.receipt?.key_text_may_remain === true;
  const copiesLeft = Number(r.receipt?.key_copies_may_remain ?? 0);
  const facts: Array<[string, string | null]> = [
    ['Subject (SHA-256)', r.subject_sha256],
    ['Reason', r.reason],
    ['Requested', r.requested_at],
    ['Ended', r.executed_at],
    ['Capsules named', r.capsule_ids ? String(r.capsule_ids.length) : null],
    ['Receipt (SHA-256)', r.receipt_sha256],
  ];
  return (
    <li className="py-2 space-y-1">
      <p className="flex flex-wrap gap-x-2">
        <strong className={`font-semibold ${tone(r, partial || keysLeft > 0 || textLeft || copiesLeft > 0)}`}>{r.state}</strong>{' '}
        <span className="break-all text-[var(--color-text)]">{r.request_id ?? 'request id not readable'}</span>
      </p>
      <p className="font-sans text-[var(--color-text)] [overflow-wrap:anywhere]">{meaning(r)}</p>
      {keysLeft > 0 && (
        <p className="font-sans text-[var(--color-status-warning)]">{unreadableKeysText(keysLeft)}</p>
      )}
      {textLeft && <p className="font-sans text-[var(--color-status-warning)]">{KEY_TEXT_MAY_REMAIN}</p>}
      {copiesLeft > 0 && <p className="font-sans text-[var(--color-status-warning)]">{keyCopiesText(copiesLeft)}</p>}
      <dl className="text-2xs text-[var(--color-text-muted)]">
        {facts.map(([name, value]) => value !== null && (
          <div key={name}>
            <dt className="inline">{name}: </dt>
            <dd className="inline break-all">{value}</dd>
          </div>
        ))}
      </dl>
    </li>
  );
}

/** The erasure queue in words. The receipts are not printed: they name the subject. */
export default function ErasureQueueList({ status }: { status: ErasureStatus }) {
  const { requests, not_erased: notErased } = status;
  const listed = requests.filter((r) => r.state === 'UNKNOWN').length;
  // An older server sends no count; the rows it lists are then the least there are.
  const unreadable = Math.max(status.unreadable ?? 0, listed);
  const notListed = unreadable - listed;
  return (
    <>
      <div>Requests: {requests.length}</div>
      {unreadable > 0 && (
        <div role="alert" className="rounded border border-[color-mix(in_oklab,var(--color-status-warning)_25%,transparent)] bg-[color-mix(in_oklab,var(--color-status-warning)_8%,transparent)] px-3 py-2 font-sans text-[var(--color-status-warning)] space-y-1">
          <p className="font-semibold">
            {unreadable} request{unreadable === 1 ? '' : 's'} in the queue cannot be read.
          </p>
          <p>
            {unreadable === 1 ? 'It' : 'Each'} may be in any state, a completed erasure too.
            {notListed > 0 && ` ${notListed} of them ${notListed === 1 ? 'is' : 'are'} not in the list below.`}
            {' '}Do not delete {unreadable === 1 ? 'the record' : 'the records'}: the backup and restore guide says how to repair one.
          </p>
        </div>
      )}
      <NotErasedNotice what="A request listed as COMPLETED destroyed its data key" stores={notErased} />
      {requests.length >= SERVER_PAGE && (
        <PartNotice shown={`The newest ${requests.length} requests.`} testId="erasure-part">
          The server lists no more here, so older ones may exist. In a terminal:{' '}
          <code className="font-mono">nova pii erasure-queue list --limit 10000</code>
        </PartNotice>
      )}
      {requests.length > 0 && (
        <ul aria-label="Erasure requests" className="divide-y divide-[var(--color-border)]">
          {requests.map((r, i) => <Request key={r.request_id ?? `row-${i}`} r={r} partial={!!notErased?.length} />)}
        </ul>
      )}
    </>
  );
}
