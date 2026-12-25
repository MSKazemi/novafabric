/** Why the redact actions are disabled for a sealed run (the server answers 409). */
export const SEALED_REDACT_REASON =
  'Sealed capsule: redacting would break the seal. To do it anyway, run '
  + "nova redact '<capsule dir>' --force-unseal --rationale '<why>'; the capsule then reads as unsealed.";

/** Shown with the redact actions of a run whose seal was removed on purpose. */
export const UNSEALED_REDACT_NOTE =
  'Unsealed capsule: redacting rewrites its files and nothing verifies the result. '
  + 'The kept old seal no longer matches them.';
