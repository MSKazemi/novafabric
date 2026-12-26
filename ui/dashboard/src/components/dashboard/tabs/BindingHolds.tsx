import type { BindingHold, UnknownBindingHold } from '../../../lib/api';

const card = 'rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-raised)] overflow-hidden';
const head = 'px-4 py-2 border-b border-[var(--color-border)] bg-[var(--color-bg-sunken)] text-xs font-mono text-[var(--color-text-muted)] uppercase tracking-wider';

/** The server writes `*` for a hold location, which belongs to no registry. */
const where = ({ registry, binding_id }: UnknownBindingHold) =>
  [registry === '*' ? 'a hold location' : registry, binding_id].filter(Boolean).join('/');

/**
 * The holds of retention bindings (`legal_hold: true`). They are declared in a retention
 * policy, so there is nothing to release here. `undefined` lists mean the server does not say.
 */
export default function BindingHolds({ holds, unknown }: { holds?: BindingHold[]; unknown?: UnknownBindingHold[] }) {
  const reported = holds !== undefined && unknown !== undefined;
  return (
    <>
      {(!reported || unknown.length > 0) && (
        <div className="flex items-start gap-2 text-xs text-[var(--color-text)]">
          <span aria-hidden="true" className="text-[var(--color-status-pending)]">⚠</span>
          {reported ? (
            <div className="min-w-0 space-y-1">
              <p>Some retention policies could not be read, so more may be held than is listed.</p>
              <ul aria-label="Binding holds not known" className="font-mono text-[11px] [overflow-wrap:anywhere]">
                {unknown.map((u) => <li key={`${where(u)} ${u.reason}`}>{where(u)}: {u.reason}</li>)}
              </ul>
            </div>
          ) : (
            <p>This server does not report the holds of retention bindings, so some may exist.</p>
          )}
        </div>
      )}
      {!!holds?.length && (
        <div className={card}>
          <p className={head}>retention bindings</p>
          <p className="px-4 pt-2 text-xs text-[var(--color-text-muted)] max-w-prose">
            Each one keeps the capsules it matches. It is changed in the retention policy of its registry, not released here.
          </p>
          <ul aria-label="Retention bindings with a legal hold" className="divide-y divide-[var(--color-border)]">
            {holds.map((h) => (
              <li key={h.hold_id} className="px-4 py-2">
                <code className="font-mono text-sm text-[var(--color-text)] [overflow-wrap:anywhere]">{h.hold_id}</code>
              </li>
            ))}
          </ul>
        </div>
      )}
    </>
  );
}
