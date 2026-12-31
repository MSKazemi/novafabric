/**
 * EvidenceCartPanel — ADR-0239 (experimental): review the session cart and
 * export it as **one** signed Evidence Bundle.
 *
 * Renders nothing while the cart is empty, so a user who never adds to it sees
 * no change (spec acceptance criterion 1). Export is `admin`-scoped and
 * audited server-side; this panel's job is to make every outcome legible:
 *
 * - **preview** — before anything is written: which statements are signed for
 *   which capsule, with which key, and which files the server creates. The export
 *   carries the preview's `expect`, so the server signs that or refuses;
 * - **progress** — a busy state while the server resolves and signs;
 * - **unresolved items** (409) — listed per item with the server's reason, and
 *   the only way forward is an explicit "export and record the omissions";
 * - **refusals** — 403 (needs admin), 413 (over the stated bound), 422,
 *   429 (another export running), 503 (audit unavailable, nothing written) —
 *   shown with the server's own message, never collapsed to "failed".
 */
import { useEffect, useRef, useState } from 'react';
import { clsx } from 'clsx';
import { api, type CartExportFailure, type CartExportOk, type CartPreviewOk } from '../../lib/api';
import { MAX_CART_ITEMS, useEvidenceCart } from '../../lib/evidenceCart';
import { FEATURE_CAPABILITY } from '../../lib/featureGate';
import ActionGateNote, { useActionAvailability } from '../ui/ActionGateNote';
import { NoCliCommand } from '../ui/CliEquivalent';

type Phase =
  | { kind: 'idle' }
  /** `plan` is `loading`, then the preview, or `none` when the server has no preview route. */
  | { kind: 'confirm'; plan: CartPreviewOk | 'loading' | 'none' }
  | { kind: 'busy' }
  | { kind: 'done'; result: CartExportOk }
  | { kind: 'failed'; failure: CartExportFailure };

const STATUS_HINT: Record<number, string> = {
  403: 'Export needs an admin-scoped credential (ADR-0228).',
  413: 'The cart is over the export bound — split it, or export from the CLI.',
  422: 'The server could not build a bundle from this cart.',
  429: 'Another cart export is running on this server — retry when it finishes.',
  503: 'The audit entry could not be written, so no bundle was kept.',
};

/** A server without the preview route answers 404 or, for a known path, 405. */
const NO_PREVIEW = new Set([404, 405]);

const failureOf = (e: unknown): CartExportFailure => ({
  ok: false, status: 0, error: null, message: (e as Error).message, remedy: null, unresolved: [],
});

/** `https://novafabric.io/redaction-proof/v0` → `redaction-proof`. */
const statementName = (predicate: string) => predicate.split('/').at(-2) || predicate;

/** What the export signs, with which key, and what it creates on the server's disk. */
function CartPlan({ plan }: { plan: CartPreviewOk }) {
  const key = plan.signing_key;
  return (
    <div data-testid="cart-export-plan" className="space-y-1 text-[var(--color-text-muted)]">
      <p>
        {key.action === 'use'
          ? <>Signs with key <code className="font-mono break-all">{key.key_id}</code> ({key.path}).</>
          : <>The server has no signing key: a <strong>new key is created</strong> and kept. Its id is not known until then.</>}
      </p>
      <p>Signed for each capsule:</p>
      <ul className="font-mono text-[11px] space-y-0.5">
        {plan.capsules.map(c => (
          <li key={c.ref} className={clsx(c.problem && 'text-[var(--color-status-failure)]')}>
            {c.run_id ?? c.ref} — {c.problem
              ? c.problem
              : <>{c.statements.map(statementName).join(', ')} · <span className="break-all">{c.capsule_hash}</span></>}
            {c.left_out.length > 0 && ` · left out, not covered by the seal: ${c.left_out.join(', ')}`}
          </li>
        ))}
      </ul>
      <p>Signed once over the whole bundle: {plan.bundle_statements.map(statementName).join(', ')}.</p>
      <p>Created on the server:</p>
      <ul className="font-mono text-[11px]">
        {plan.creates.map(f => <li key={f.path} className="break-all">{f.path} — {f.what}</li>)}
      </ul>
      <p>Added to: {plan.appends_to.map(f => `${f.path} (${f.what})`).join(', ')}.</p>
      {plan.legal_holds.length > 0 && <p>Legal holds disclosed: {plan.legal_holds.join(', ')}.</p>}
      {plan.legal_hold_status_unknown_count > 0 && (
        <p>Legal-hold status unknown for {plan.legal_hold_status_unknown_count} item(s); the bundle says so.</p>
      )}
      {plan.not_checked.length > 0 && <p>Not checked yet: {plan.not_checked.join('; ')}.</p>}
      {plan.unresolved.length > 0 && (
        <>
          <p className="text-[var(--color-status-failure)]">{plan.unresolved.length} reference(s) could not be resolved:</p>
          <ul className="font-mono text-[11px]">
            {plan.unresolved.map(u => (
              <li key={`${u.kind}:${u.ref}`}>{u.kind} {u.ref} — {u.unresolved_reason ?? 'unresolved'}</li>
            ))}
          </ul>
        </>
      )}
    </div>
  );
}

export default function EvidenceCartPanel({ onFlash }: {
  onFlash?: (tone: 'success' | 'error', text: string) => void;
}) {
  const cart = useEvidenceCart();
  const [phase, setPhase] = useState<Phase>({ kind: 'idle' });
  const [open, setOpen] = useState(false);
  // The confirmation is inline, not a modal: focus goes into it when it opens and back
  // to the button that opened it when it is cancelled.
  const openerRef = useRef<HTMLButtonElement>(null);
  const confirmRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (phase.kind === 'confirm') confirmRef.current?.focus();
  }, [phase.kind]);
  // The button that had focus goes away with the confirmation: without this, focus falls
  // back to the top of the page while the bundle is signed.
  const outcomeRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const held = document.activeElement;
    if (phase.kind !== 'idle' && phase.kind !== 'confirm' && (!held || held === document.body)) {
      outcomeRef.current?.focus();
    }
  }, [phase.kind]);
  // Counts the previews asked for, so an answer that arrives after a cancel is dropped.
  const asked = useRef(0);
  const cancelConfirm = () => {
    asked.current += 1;
    openerRef.current?.focus();
    setPhase({ kind: 'idle' });
  };
  const openConfirm = async () => {
    const mine = ++asked.current;
    setPhase({ kind: 'confirm', plan: 'loading' });
    let next: Phase;
    try {
      const res = await api.previewEvidenceCart(cart.items);
      if (res.ok) next = { kind: 'confirm', plan: res };
      else if (NO_PREVIEW.has(res.status)) next = { kind: 'confirm', plan: 'none' };
      else next = { kind: 'failed', failure: res };
    } catch (e) {
      next = { kind: 'failed', failure: failureOf(e) };
    }
    if (asked.current === mine) setPhase(next);
  };
  // #283, #276: disabled, with the reason and the CLI alternative, only when
  // /api/version says POST /api/evidence/cart/export is not mounted, or that this
  // credential does not hold its scope. A 401/403 from the export itself reads as
  // a refusal; the server stays authoritative.
  const exportGate = useActionAvailability(
    FEATURE_CAPABILITY.evidenceCartExport,
    phase.kind === 'failed' ? phase.failure.status : null,
  );

  if (cart.items.length === 0 && phase.kind !== 'done') return null;

  const over = cart.items.length > MAX_CART_ITEMS;

  const runExport = async (acceptUnresolved: boolean, plan?: CartPreviewOk) => {
    setPhase({ kind: 'busy' });
    try {
      const res = await api.exportEvidenceCart(cart.items, {
        accept_unresolved: acceptUnresolved, ...(plan ? { expect: plan.expect } : {}),
      });
      if (res.ok) {
        setPhase({ kind: 'done', result: res });
        onFlash?.('success', `Cart bundle written: ${res.bundle_path}`);
      } else {
        setPhase({ kind: 'failed', failure: res });
      }
    } catch (e) {
      setPhase({ kind: 'failed', failure: failureOf(e) });
    }
  };
  const plan = phase.kind === 'confirm' && typeof phase.plan === 'object' ? phase.plan : undefined;
  // Only an omission can be accepted: a refused capsule stops the export whatever is chosen.
  const omissionsOnly = !!plan && plan.unresolved.length > 0
    && plan.capsules.length > 0 && plan.capsules.every(c => !c.problem);

  return (
    <section
      aria-label="Evidence cart"
      data-testid="evidence-cart"
      className="lg:col-span-2 rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-raised)] px-3 py-2 text-xs"
    >
      <div className="flex items-center gap-2 flex-wrap">
        <button
          type="button"
          onClick={() => setOpen(o => !o)}
          aria-expanded={open}
          className="font-mono uppercase tracking-wider text-[10px] text-[var(--color-text-muted)] hover:text-[var(--color-text)]"
        >
          {open ? '▾' : '▸'} Evidence cart ({cart.items.length})
        </button>
        <span className="text-[10px] text-[var(--color-text-faint)]">
          experimental · references only, resolved once at export · cleared when this browser session ends
        </span>
        <span className="ml-auto flex items-center gap-1.5">
          <button
            type="button"
            onClick={() => { asked.current += 1; cart.clear(); setPhase({ kind: 'idle' }); }}
            disabled={phase.kind === 'busy' || cart.items.length === 0}
            className="px-2 py-0.5 rounded border border-[var(--color-border)] text-[10px] text-[var(--color-text-muted)] hover:text-[var(--color-text)] disabled:opacity-40"
          >Clear</button>
          <button
            ref={openerRef}
            type="button"
            data-testid="cart-export"
            onClick={() => { void openConfirm(); }}
            disabled={phase.kind === 'busy' || cart.items.length === 0 || over || !exportGate.enabled}
            aria-describedby={exportGate.enabled ? undefined : 'cart-export-unavailable'}
            title={!exportGate.enabled
              ? `${exportGate.unavailable ? 'Not available on this server' : 'Not permitted'}: ${exportGate.reason}`
              : over ? `At most ${MAX_CART_ITEMS} items per export` : 'Export the cart as one signed Evidence Bundle'}
            className={clsx(
              'px-2 py-0.5 rounded border text-[10px] font-medium',
              'border-[var(--color-accent)] text-[var(--color-accent)] hover:bg-[var(--color-accent)] hover:text-[var(--color-accent-fg)]',
              'disabled:opacity-40 disabled:cursor-not-allowed',
            )}
          >{phase.kind === 'busy' ? 'Exporting…' : 'Export cart'}</button>
        </span>
      </div>

      {!exportGate.enabled && (
        <div className="mt-2">
          <ActionGateNote id="cart-export-unavailable" availability={exportGate} />
        </div>
      )}

      {over && (
        <p role="alert" className="mt-1 text-[var(--color-status-failure)]">
          {cart.items.length} items — one export is bounded at {MAX_CART_ITEMS}. Remove some items first.
        </p>
      )}

      {open && cart.items.length > 0 && (
        <ol className="mt-2 space-y-1">
          {cart.items.map(item => (
            <li key={`${item.kind}:${item.ref}`} className="flex items-center gap-2 font-mono text-[11px]">
              <span className="text-[var(--color-text-faint)] w-14 shrink-0">{item.kind}</span>
              <span className="truncate" title={item.ref}>{item.ref}</span>
              <span className="text-[10px] text-[var(--color-text-faint)] shrink-0">{item.added_at.slice(0, 19)}</span>
              <button
                type="button"
                onClick={() => {
                  // The preview shown is of another selection now.
                  if (phase.kind === 'confirm') { asked.current += 1; setPhase({ kind: 'idle' }); }
                  cart.remove(item.kind, item.ref);
                }}
                aria-label={`Remove ${item.ref} from the cart`}
                className="ml-auto text-[var(--color-text-faint)] hover:text-[var(--color-status-failure)]"
              >×</button>
            </li>
          ))}
        </ol>
      )}

      {phase.kind === 'confirm' && (
        <div
          ref={confirmRef}
          role="dialog"
          aria-label="Confirm cart export"
          tabIndex={-1}
          onKeyDown={e => { if (e.key === 'Escape') cancelConfirm(); }}
          className="mt-2 rounded border border-[var(--color-border)] p-2 space-y-1"
        >
          <p>
            Export {cart.items.length} reference{cart.items.length === 1 ? '' : 's'} as one signed Evidence Bundle.
            The bundle states it is an <strong>operator-curated subset</strong>, discloses any legal holds,
            and the export is recorded in the hash-chained audit log. Requires an <code>admin</code> credential.
          </p>
          <NoCliCommand>builds this cart bundle. <code className="font-mono">nova verify</code> checks the file offline.</NoCliCommand>
          {phase.plan === 'loading' && (
            <p role="status" className="text-[var(--color-text-muted)]">Working out what will be signed…</p>
          )}
          {plan && <CartPlan plan={plan} />}
          {phase.plan === 'none' && <ul className="list-disc pl-4 text-[var(--color-text-muted)]">
            <li>The server writes a new .zip in the server’s evidence directory.</li>
            <li>It signs with its local signing key; if it has no signing key yet, one is created now and kept.</li>
            <li>It adds an entry to the audit log, also when the export is refused after signing starts.</li>
          </ul>}
          {plan && !plan.exportable && !omissionsOnly && (
            <p role="alert" className="text-[var(--color-status-failure)]">
              This cart cannot be exported as it is. Remove the items named above, then try again.
            </p>
          )}
          <div className="flex gap-2">
            {omissionsOnly ? (
              <button
                type="button"
                onClick={() => runExport(true, plan)}
                className="px-2 py-0.5 rounded border border-[var(--color-border)] text-[var(--color-text)]"
              >Export anyway and record the omissions</button>
            ) : (
              <button
                type="button"
                onClick={() => runExport(false, plan)}
                disabled={phase.plan === 'loading' || (!!plan && !plan.exportable)}
                className="px-2 py-0.5 rounded border border-[var(--color-accent)] text-[var(--color-accent)] disabled:opacity-40 disabled:cursor-not-allowed"
              >Export</button>
            )}
            <button type="button" onClick={cancelConfirm} className="px-2 py-0.5 rounded border border-[var(--color-border)]">Cancel</button>
          </div>
        </div>
      )}

      <div ref={outcomeRef} tabIndex={-1}>
      {phase.kind === 'busy' && (
        <p role="status" aria-live="polite" className="mt-2 text-[var(--color-text-muted)]">
          Resolving references and signing the bundle…
        </p>
      )}

      {phase.kind === 'done' && (
        <div role="status" data-testid="cart-export-done" className="mt-2 space-y-0.5 text-[var(--color-status-success)]">
          <p>Bundle written: <code className="font-mono">{phase.result.bundle_path}</code></p>
          <p className="text-[var(--color-text-muted)] font-mono text-[10px]">
            sha256 {phase.result.bundle_sha256.slice(0, 16)}… · {phase.result.capsule_count} capsules · audit {phase.result.audit_entry_hash.slice(0, 12)}…
            {phase.result.contains_held_evidence && ' · contains held evidence'}
            {phase.result.unresolved.length > 0 && ` · ${phase.result.unresolved.length} omission(s) recorded`}
          </p>
          <p className="text-[var(--color-text-muted)]">Check it: <code className="font-mono">{phase.result.cli_verify}</code></p>
        </div>
      )}

      {phase.kind === 'failed' && (
        <div role="alert" data-testid="cart-export-error" className="mt-2 space-y-1 text-[var(--color-status-failure)]">
          <p>
            {phase.failure.error === 'unresolved_items'
              ? `${phase.failure.unresolved.length} reference(s) could not be resolved — nothing was exported.`
              : phase.failure.message}
          </p>
          {STATUS_HINT[phase.failure.status] && phase.failure.error !== 'unresolved_items' && (
            <p className="text-[var(--color-text-muted)]">{STATUS_HINT[phase.failure.status]}</p>
          )}
          {phase.failure.unresolved.length > 0 && (
            <>
              <ul className="font-mono text-[11px] text-[var(--color-text-muted)]">
                {phase.failure.unresolved.map(u => (
                  <li key={`${u.kind}:${u.ref}`}>{u.kind} {u.ref} — {u.unresolved_reason ?? 'unresolved'}</li>
                ))}
              </ul>
              <button
                type="button"
                onClick={() => runExport(true)}
                className="px-2 py-0.5 rounded border border-[var(--color-border)] text-[var(--color-text)]"
              >Export anyway and record the omissions</button>
            </>
          )}
          {!!phase.failure.changed?.length && (
            <ul className="font-mono text-[11px] text-[var(--color-text-muted)]">
              {phase.failure.changed.map(line => <li key={line}>{line}</li>)}
            </ul>
          )}
          {phase.failure.remedy && phase.failure.error !== 'unresolved_items' && (
            <p className="text-[var(--color-text-muted)]">{phase.failure.remedy}</p>
          )}
          {exportGate.status === 'denied' && <ActionGateNote availability={exportGate} />}
        </div>
      )}
      </div>
    </section>
  );
}
