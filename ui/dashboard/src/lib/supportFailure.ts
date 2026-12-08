/** Failure kinds that get their own support-handoff guidance. */
export type SupportFailureKind = 'unauthorized' | 'forbidden' | 'timeout';

/**
 * Why the app is on the connect screen. The kind is classified where the error
 * is caught: the message alone cannot be turned back into it.
 */
export interface ConnectFailure {
  message: string;
  kind: SupportFailureKind | null;
}

/**
 * Classify an error from the connect and doctor requests, using `status` on
 * ServeApiError and the `name` of ServeTimeoutError (lib/api.ts). Returns null
 * for anything else, so the caller keeps its generic guidance. Pure; never
 * reads the message text.
 */
export function classifySupportFailure(error: unknown): SupportFailureKind | null {
  if (typeof error !== 'object' || error === null) return null;
  const { status, name } = error as { status?: unknown; name?: unknown };
  if (status === 401) return 'unauthorized';
  if (status === 403) return 'forbidden';
  if (name === 'TimeoutError') return 'timeout';
  return null;
}
