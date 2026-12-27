/** Why the redact actions are disabled for a sealed run (the server answers 409). */
export const SEALED_REDACT_REASON =
  'Sealed capsule: redacting would break the seal. To do it anyway, run '
  + "nova redact '<capsule dir>' --force-unseal --rationale '<why>'; the capsule then reads as unsealed.";

/** Shown with the redact actions of a run whose seal was removed on purpose. */
export const UNSEALED_REDACT_NOTE =
  'Unsealed capsule: redacting rewrites its files and nothing verifies the result. '
  + 'The kept old seal no longer matches them.';

/**
 * What to say when a redaction returns. `derived_copies_cleared: false` means the
 * capsule is redacted and its earlier text may still be readable elsewhere, so it
 * must not read as success. An older server sends no such field.
 */
export function redactionFlash(res: {
  findings_count: number;
  derived_copies_cleared?: boolean;
}): { tone: 'success' | 'error'; text: string } {
  const findings = `${res.findings_count} finding${res.findings_count === 1 ? '' : 's'}`;
  if (res.derived_copies_cleared === false) {
    return {
      tone: 'error',
      text: `Capsule redacted (${findings}), but its earlier text may remain in the search index or a cache. `
        + 'Redact again when nothing else is using them.',
    };
  }
  return { tone: 'success', text: `Redaction proof rewritten — ${findings}` };
}
