/**
 * Evidence bundle download without the dashboard token in the URL.
 *
 * A browser download is a navigation and cannot carry an `Authorization`
 * header, so the old links put `?token=` in the URL, where it stayed in
 * browser history and server logs. Instead, mint a single-use ticket over
 * `fetch()` (header auth), then navigate to the download with `?ticket=`:
 * valid once, for 60 s, for that bundle only.
 */
import { api, getConnection } from './api';

/** Start a browser download of `url` (an `<a download>` click: same tab, no navigation away). */
export function startBrowserDownload(url: string, filename: string): void {
  // Only an http(s) URL may become a link target: the server base comes from stored
  // connection state, and a `javascript:` or `data:` URL must never be followed.
  const target = new URL(url, window.location.href);
  if (target.protocol !== 'http:' && target.protocol !== 'https:') {
    throw new Error(`refusing to download from a ${target.protocol} URL`);
  }
  const a = document.createElement('a');
  a.href = target.href;
  a.download = filename;
  a.rel = 'noopener';
  a.style.display = 'none';
  document.body.appendChild(a);
  try {
    a.click();
  } finally {
    a.remove();
  }
}

/**
 * Mint a ticket for `bundleId` and start the download. Rejects (and downloads
 * nothing) when the ticket cannot be minted; a 401 also drops the session, as
 * every other request does.
 */
export async function downloadEvidenceBundle(
  bundleId: string,
  start: (url: string, filename: string) => void = startBrowserDownload,
): Promise<void> {
  const minted = await api.mintEvidenceDownloadTicket(bundleId);
  const { base } = getConnection();
  const path = `/api/evidence/${encodeURIComponent(bundleId)}/download`;
  start(`${base}${path}?ticket=${encodeURIComponent(minted.ticket)}`, `evidence-${bundleId}.zip`);
}
