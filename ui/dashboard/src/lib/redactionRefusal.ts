/**
 * The 409 of an export the redaction check refused: the one refusal the CLI can waive
 * (`--allow-unsafe-skips`). A seal that does not verify says something else, and no
 * flag waives it.
 */
export function isRedactionRefusal(message: string | null | undefined): boolean {
  return !!message && message.includes('set allow_unsafe_skips');
}
