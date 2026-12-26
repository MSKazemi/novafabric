/**
 * One registered eval card (`nova eval card show` / `card verify`). A signature is
 * checked only against a public key the user pastes: the server reads no key of its
 * own, and nothing but a public key is sent. The server repeats a refused value in its
 * answer unless it recognises a private key in it, which it cannot in every form, so the
 * browser must not send one.
 */
import { useCallback, useEffect, useState, type ReactNode } from 'react';
import { Button } from '../../../ui/primitives';
import StatusMark, { type StatusTone } from '../../../ui/primitives/StatusMark';
import { FIELD_EDGE } from '../../../../lib/fieldClass';
import ResultView from '../../commands/ResultView';
import { HEADING, INPUT, LABEL, MUTED, PANEL, ReadFailed, Reading, useRead } from './reads';

export interface CardCheckRecord {
  ref: string;
  digest: string;
  signed_by: string | null;
  key: 'pinned' | 'local' | 'none';
  key_fingerprint: string | null;
  signature_ok: boolean | null;
  calibration_present: boolean;
  notice: string;
}

/** One PEM block holding an Ed25519 SubjectPublicKeyInfo: a fixed head, then 32 bytes. */
function isPublicKey(text: string): boolean {
  const block = /^-----BEGIN PUBLIC KEY-----\s([A-Za-z0-9+/=\s]+)-----END PUBLIC KEY-----$/.exec(text);
  return block !== null && /^MCowBQYDK2VwAyEA[A-Za-z0-9+/]{43}=$/.test(block[1].replace(/\s/g, ''));
}

/** A private key as PEM or JWK, to name the mistake; anything else is refused without a guess. */
const looksPrivate = (text: string) => text.includes('PRIVATE KEY') || /"d"\s*:/.test(text);

function Line({ tone, children }: { tone: StatusTone; children: ReactNode }) {
  return (
    <li className="flex items-start gap-2">
      <StatusMark tone={tone} size={12} className="mt-0.5" />
      <span className="min-w-0 break-words">{children}</span>
    </li>
  );
}

function Checked({ check }: { check: CardCheckRecord }) {
  const signature = check.signature_ok;
  return (
    <div data-testid="card-check" className="space-y-2 rounded border border-[var(--color-border)] p-3 text-xs text-[var(--color-text)]">
      <p className="font-mono break-all">{check.ref}</p>
      <ul className="space-y-1">
        <Line tone={signature === null ? 'neutral' : signature ? 'success' : 'failure'}>
          {signature === null
            ? 'Signature not checked: no public key was given'
            : signature
              ? 'Signature matches the public key you gave'
              : 'Signature does not match the public key you gave'}
        </Line>
        <Line tone="neutral">{check.signed_by ? `Claims to be signed by ${check.signed_by}` : 'The card is not signed'}</Line>
        <Line tone={check.calibration_present ? 'neutral' : 'failure'}>
          {check.calibration_present
            ? 'No required calibration is missing'
            : 'Calibration is missing, and a judge card needs one'}
        </Line>
      </ul>
      <p className="font-mono text-2xs text-[var(--color-text-muted)] break-all">{check.digest}</p>
      {check.key_fingerprint && (
        <p className="text-2xs text-[var(--color-text-muted)] break-all">
          Key you gave: <span className="font-mono">{check.key_fingerprint}</span>
        </p>
      )}
      <p className={MUTED}>{check.notice}</p>
    </div>
  );
}

export default function CardsPanel({ onCheck, onKeyChange }: {
  /** A signature was checked against the user's key: `matched` for the card `digest`. */
  onCheck: (digest: string, matched: boolean) => void;
  /** The key was edited: what was checked with the earlier one no longer stands. */
  onKeyChange: () => void;
}) {
  const [ref, setRef] = useState('');
  const [key, setKey] = useState('');
  const show = useRead();
  const verify = useRead();
  const at = ref.trim().lastIndexOf('@');
  const named = at > 0 && at < ref.trim().length - 1;
  const given = key.trim();
  const refused = given !== '' && !isPublicKey(given);

  const runVerify = useCallback(() => {
    show.reset();
    verify.run('eval-card-verify', { ref: ref.trim(), ...(given ? { trusted_key: given } : {}) });
  }, [show.reset, verify.run, ref, given]);
  const editKey = (next: string) => {
    if (next.trim() !== given) {
      verify.reset();
      onKeyChange();
    }
    setKey(next);
  };
  const runShow = useCallback(() => {
    verify.reset();
    show.run('eval-card-show', { ref: ref.trim() });
  }, [verify.reset, show.run, ref]);

  const check = verify.outcome?.state === 'done' ? (verify.outcome.answer.result as CardCheckRecord) : null;
  useEffect(() => {
    if (check && check.key === 'pinned' && typeof check.signature_ok === 'boolean') onCheck(check.digest, check.signature_ok);
  }, [check, onCheck]);

  const failed = verify.outcome && !['loading', 'done', 'cancelled'].includes(verify.outcome.state);

  return (
    <section aria-label="Eval cards" className={PANEL}>
      <h3 className={HEADING}>Eval cards</h3>
      <p className={MUTED}>
        A score names its card by digest. Give a card as id@version to check it; the scores that name the same digest
        then show the result.
      </p>
      <form
        className="space-y-2"
        onSubmit={(event) => {
          event.preventDefault();
          if (named && !refused) runVerify();
        }}
      >
        <label className={`${LABEL} sm:max-w-md`}>
          Card (id@version)
          <input value={ref} onChange={(e) => setRef(e.target.value)} placeholder="help@1.0.0" className={`${FIELD_EDGE} ${INPUT}`} />
        </label>
        <label className={`${LABEL} sm:max-w-xl`}>
          Public key (optional)
          <textarea
            value={key}
            onChange={(e) => editKey(e.target.value)}
            rows={3}
            spellCheck={false}
            placeholder="-----BEGIN PUBLIC KEY-----"
            className={`${FIELD_EDGE} ${INPUT}`}
          />
        </label>
        {refused && (
          <p role="alert" className="text-xs text-[var(--color-status-failure)]">
            {looksPrivate(given)
              ? 'This is a private key. Paste the public key. Nothing was sent.'
              : 'Paste one PEM Ed25519 public key, with its BEGIN PUBLIC KEY and END PUBLIC KEY lines. Nothing was sent.'}
          </p>
        )}
        <div className="flex flex-wrap gap-2">
          <Button type="submit" disabled={!named || refused}>Verify card</Button>
          <Button onClick={runShow} disabled={!named}>Show card</Button>
        </div>
      </form>
      {verify.outcome?.state === 'loading' && <Reading>Checking the card…</Reading>}
      {failed && <ReadFailed what="the card check" outcome={verify.outcome as Parameters<typeof ReadFailed>[0]['outcome']} onRetry={runVerify} />}
      {check && <Checked check={check} />}
      <ResultView outcome={show.outcome} command="nova eval card show" onCancel={show.cancel} />
    </section>
  );
}
