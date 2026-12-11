/**
 * Loading one TV-5 snapshot window, and what the panel says when that fails.
 *
 * A non-OK answer used to be dropped without a word: the canvas kept the previous
 * window's graph while the time slider showed the newly picked window as selected (or,
 * on the first load, "No snapshot data yet" for a read that had failed). Here a non-OK
 * answer is an error, the failure text says which window is still on screen, and only
 * the newest load may apply its result, so a slow answer for an older window cannot
 * replace the one picked after it.
 */

/** Fetches a URL with the serve token already attached (the panel passes `authFetch`). */
export type SnapshotFetch = (url: string, init?: RequestInit) => Promise<Response>;

export type Snapshot = Record<string, unknown>;

function asSnapshot(value: unknown): Snapshot {
  if (value === null || typeof value !== "object" || Array.isArray(value)) {
    throw new Error("snapshot is not an object");
  }
  return value as Snapshot;
}

/** Load window `windowId`; throws on a non-OK answer or a body that is not an object. */
export async function fetchTv5Snapshot(fetchImpl: SnapshotFetch, windowId: string): Promise<Snapshot> {
  // Prefer msgpack if available; fall back to JSON.
  const resp = await fetchImpl(`/api/tv5/snapshot/${encodeURIComponent(windowId)}`, {
    headers: { Accept: "application/msgpack, application/json;q=0.9" },
  });
  if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
  const contentType = resp.headers.get("content-type") ?? "";
  if (contentType.includes("msgpack")) {
    const buffer = await resp.arrayBuffer();
    let decoded: unknown;
    try {
      const { decode } = await import("@msgpack/msgpack");
      decoded = decode(new Uint8Array(buffer));
    } catch {
      // @msgpack/msgpack not bundled — fall back to JSON text decode
      decoded = JSON.parse(new TextDecoder().decode(buffer));
    }
    return asSnapshot(decoded);
  }
  return asSnapshot(await resp.json());
}

/** The panel's message for a failed load: the window, the reason, and what is still shown. */
export function snapshotFailureText(windowId: string, error: unknown, shownWindowId: string | null): string {
  const reason = error instanceof Error ? error.message : String(error);
  const shown = shownWindowId === null ? "nothing is shown" : `still showing window ${shownWindowId}`;
  return `Failed to load snapshot ${windowId}: ${reason} — ${shown}`;
}

/** Numbers each load; only the newest one started may apply its result. */
export interface LoadSequencer {
  start(): number;
  isLatest(ticket: number): boolean;
}

export function createLoadSequencer(): LoadSequencer {
  let latest = 0;
  return {
    start: () => ++latest,
    isLatest: (ticket) => ticket === latest,
  };
}
