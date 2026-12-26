import type { HoldsListResult } from './api';

/**
 * The count beside "Holds". Registry holds are counted; a zero is shown only when the server
 * says that no retention binding holds and that every policy was read.
 */
export function holdBadgeCount({ total_active, binding_holds, binding_holds_unknown }: HoldsListResult): number | undefined {
  if (total_active > 0) return total_active;
  const none = binding_holds?.length === 0 && binding_holds_unknown?.length === 0;
  return none ? 0 : undefined;
}
