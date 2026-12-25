/** What the two views of `GET /api/storage/manifest-chain` say about an answer. */
import type { api } from './api';

export type ManifestChain = Awaited<ReturnType<typeof api.storageManifestChain>>;
export type ChainEntry = ManifestChain['entries'][number];

/** Said on both views. A Python test fails when a part of the product starts to write it. */
export const CHAIN_WRITER =
  'No nova command writes this chain: your own Python code does, with ObjectCapsuleStore.put_capsule().';

/** What the entries shown leave out. */
export function chainWarnings(chain: ManifestChain): string[] {
  const warnings: string[] = [];
  const n = chain.unreadable_entries;
  if (n) warnings.push(`${n} manifest ${n === 1 ? 'entry' : 'entries'} could not be read.`);
  if (chain.truncated) {
    warnings.push('The store holds more objects than one request lists: newer entries may be missing.');
  }
  if (chain.timed_out) {
    warnings.push('The read stopped at its time limit: entries may be missing, newer ones too.');
  }
  return warnings;
}

/** "None yet" only when the server read the chain and every entry in it. */
export function emptyChainText(chain: ManifestChain): string {
  if (chain.available === false) return `The manifest chain is not read here: ${chain.unavailable_reason}.`;
  if (chain.error) return `Manifest chain unknown: ${chain.error}.`;
  if (!chain.configured) return 'The manifest chain was not read.';
  return chainWarnings(chain).join(' ') || 'No manifest entries yet.';
}
