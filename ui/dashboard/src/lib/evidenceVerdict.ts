import { ServeApiError } from './api';
import type { VerifyResult } from './api';

/** One inline badge in the Evidence tab's Integrity column. `ok: null` renders neutral. */
export interface VerdictBadge {
  label: string;
  ok: boolean | null;
  title: string;
}

/**
 * Content badge: manifest_hash, every artifact digest, no missing/extra member, and
 * every signed subject recomputed from the bundle (M11, the `nova verify` recipe).
 * `null` for an older server that does not report these checks.
 */
export function contentBadge(r: VerifyResult): VerdictBadge {
  const parts = [r.manifest_hash_ok, r.artifacts_ok, r.complete, r.no_extras, r.subjects_ok];
  const ok = parts.every((p) => p === undefined) ? null : parts.every((p) => p === true);
  return {
    label: 'content',
    ok,
    title:
      "Artifact digests, manifest_hash and signed subjects recomputed from the bundle — the same checks as `nova verify '<bundle>.zip'`.",
  };
}

/**
 * Signer badge. The verifying key ships inside the bundle, so a passing signature only
 * proves consistency; `anchored` means every signer is in the operator's trust list
 * (NOVAFABRIC_EVIDENCE_TRUSTED_KEYS). `unanchored` is neutral, never a check mark.
 */
export function signerBadge(r: VerifyResult): VerdictBadge | null {
  const fps = (r.signer_fingerprints ?? []).join(', ');
  switch (r.signer_trust) {
    case 'anchored':
      return { label: 'signer', ok: true, title: `Signed by a trusted key: ${fps}` };
    case 'untrusted':
      return { label: 'signer untrusted', ok: false, title: `Signer is not in the trust list: ${fps}` };
    case 'unanchored':
      return {
        label: 'signer unanchored',
        ok: null,
        title:
          `Origin not established: signatures verify only under the key shipped in the bundle (${fps}). ` +
          'Configure NOVAFABRIC_EVIDENCE_TRUSTED_KEYS on the server to pin signers.',
      };
    case 'none':
      return { label: 'signer', ok: false, title: 'No attestation signature verified.' };
    default:
      return null;
  }
}

/**
 * The server's reason when a rejected verify request is itself the verdict "not valid":
 * an archive the verifier cannot accept is answered 422 with `valid: false`. Null when
 * the request gave no verdict.
 */
export function refusedAsInvalid(e: unknown): string | null {
  if (!(e instanceof ServeApiError)) return null;
  const body = e.body as { valid?: unknown } | null | undefined;
  return body?.valid === false ? e.message : null;
}

export interface BundleVerdict {
  // `none`: the server answered with no verdict. It is not a `fail`.
  status: 'pass' | 'warn' | 'fail' | 'none';
  message: string;
  details: string[];
}

/** The server's verdict on one bundle in words; only a fully signed, pinned one passes. */
export function bundleVerdict(r: VerifyResult): BundleVerdict {
  const unsigned = r.unsigned_members ?? [];
  const notes = r.seal_notes ?? [];
  if (typeof r.valid !== 'boolean') {
    return { status: 'none', message: 'the server returned no verdict', details: r.errors ?? [] };
  }
  if (!r.valid) {
    return {
      status: 'fail',
      message: 'Verification FAILED — this bundle may have been tampered with.',
      details: r.errors ?? [],
    };
  }
  if (r.members_signed === false) {
    return {
      status: 'warn',
      message: `Signed content verifies, but ${unsigned.length} member(s) are not covered by any signature (legacy bundle).`,
      details: unsigned,
    };
  }
  if (r.scope_note) {
    // Before every other note: a selection must never read as the whole.
    return {
      status: 'warn',
      message:
        `Signed content verifies. ${r.scope_note}.` +
        (r.signer_trust === 'anchored' ? '' : ' The signer is not pinned.'),
      details: notes,
    };
  }
  if (notes.length > 0) {
    return {
      status: 'warn',
      message:
        'Signed content verifies, but the capsule seal did not cover every file of the run.' +
        (r.signer_trust === 'anchored' ? '' : ' The signer is not pinned.'),
      details: notes,
    };
  }
  if (r.signer_trust === 'anchored') {
    return {
      status: 'pass',
      message: 'Every member verifies and the signer is an operator-trusted key.',
      details: r.signer_fingerprints ?? [],
    };
  }
  return {
    status: 'warn',
    message: 'The bundle is consistent, but its signer is not pinned (no evidence trust list) — this proves consistency, not who signed it.',
    details: r.signer_fingerprints ?? [],
  };
}
