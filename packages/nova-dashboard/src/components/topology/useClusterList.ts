/**
 * The cluster list behind the Table and Treemap views.
 *
 * `rows` is null until a list has been read: an unread list is not an empty one. A failed
 * reload keeps the last rows and sets `error`, so a view can say that they are not current.
 */

import { useCallback, useEffect, useRef, useState } from "react";
import { clusterListUrl } from "../../api/endpoints.js";
import { authFetch } from "../../auth/serveToken.js";
import type { ClusterRow } from "../../views/treemap.js";
import { createLoadSequencer } from "./snapshotLoad.js";

export interface ClusterList {
  rows: ClusterRow[] | null;
  error: string | null;
  loading: boolean;
  reload: () => void;
}

/** @param version a new value reads the list again: the server's clusters have changed. */
export function useClusterList(token: string, version = 0): ClusterList {
  const [rows, setRows] = useState<ClusterRow[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const loads = useRef(createLoadSequencer()).current;

  const reload = useCallback(() => {
    const ticket = loads.start();
    setLoading(true);
    void authFetch(token, clusterListUrl(window.location))
      .then((r) => {
        if (!r.ok) throw new Error(`HTTP ${r.status}`);
        return r.json();
      })
      .then((data: unknown) => {
        if (!Array.isArray(data)) throw new Error("cluster list is not a list");
        if (!loads.isLatest(ticket)) return;
        setRows(data as ClusterRow[]);
        setError(null);
        setLoading(false);
      })
      .catch((e: unknown) => {
        if (!loads.isLatest(ticket)) return;
        setError(String(e));
        setLoading(false);
      });
  }, [token, loads]);

  useEffect(() => {
    reload();
    return () => {
      loads.start(); // an answer that comes after this is for a view that is gone
    };
  }, [reload, loads, version]);

  return { rows, error, loading, reload };
}

/** What a view says about a failed list read. */
export function clusterListProblem(list: ClusterList): string | null {
  if (list.error === null) return null;
  if (list.rows === null) return `The cluster list could not be loaded (${list.error}).`;
  return (
    `Reload failed (${list.error}). The clusters below are from the last successful load ` +
    "and may not match the server."
  );
}
