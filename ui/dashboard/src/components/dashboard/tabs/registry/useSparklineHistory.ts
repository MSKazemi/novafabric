/**
 * Lazy sparkline eval-history loading via IntersectionObserver: a row's trend
 * cell registers itself and its history is fetched the first time it scrolls
 * into view. A failed read is kept apart from an empty history: both used to
 * leave the cell blank, which reads as "never evaluated".
 */
import { useState, useEffect, useCallback, useRef } from 'react';
import { api } from '../../../../lib/api';
import { isRefusal } from '../../../../lib/freshness';
import { readFailureText } from '../../../../lib/capabilityState';
import type { EvalHistoryEntry } from '../../EvalSparkline';

export interface SparklineHistoryState {
  sparklineHistory: Record<string, EvalHistoryEntry[]>;
  /** Why an asset's last read failed; no entry once a read succeeded. */
  sparklineErrors: Record<string, string>;
  rowRefCallback: (el: HTMLTableCellElement | null, assetId: string) => void;
  /**
   * Force-refetch one asset's history (used right after an eval run —
   * the IntersectionObserver won't re-fire for an already-visible row), and
   * the retry after a failed read.
   */
  refetch: (assetId: string) => void;
}

export function useSparklineHistory(): SparklineHistoryState {
  // Sparkline history cache: assetId → history array. Populated lazily by IntersectionObserver.
  const [sparklineHistory, setSparklineHistory] = useState<Record<string, EvalHistoryEntry[]>>({});
  const [sparklineErrors, setSparklineErrors] = useState<Record<string, string>>({});
  // Tracks which asset IDs have been fetched. useRef to avoid re-render loops inside observer callback.
  const fetchedIds = useRef<Set<string>>(new Set());
  const observerRef = useRef<IntersectionObserver | null>(null);

  const load = useCallback((assetId: string) => {
    api.getEvalHistory(assetId, 10)
      .then((data) => {
        setSparklineHistory((prev) => ({ ...prev, [assetId]: data.history as EvalHistoryEntry[] }));
        setSparklineErrors(({ [assetId]: _cleared, ...rest }) => rest);
      })
      .catch((e: unknown) => {
        // An earlier history stays on screen, marked by the error beside it; a refused read removes it.
        if (isRefusal(e)) setSparklineHistory(({ [assetId]: _refused, ...rest }) => rest);
        setSparklineErrors((prev) => ({ ...prev, [assetId]: readFailureText(e) }));
      });
  }, []);

  // IntersectionObserver callback ref for sparkline lazy loading
  const rowRefCallback = useCallback((el: HTMLTableCellElement | null, assetId: string) => {
    if (!el) return;
    if (!observerRef.current) {
      observerRef.current = new IntersectionObserver(
        (entries) => {
          for (const entry of entries) {
            if (!entry.isIntersecting) continue;
            const id = (entry.target as HTMLElement).dataset.assetId;
            if (!id || fetchedIds.current.has(id)) continue;
            fetchedIds.current.add(id);
            load(id);
          }
        },
        { threshold: 0.1 },
      );
    }
    el.dataset.assetId = assetId;
    observerRef.current.observe(el);
  }, [load]);

  // Disconnect observer on unmount
  useEffect(() => () => { observerRef.current?.disconnect(); }, []);

  return { sparklineHistory, sparklineErrors, rowRefCallback, refetch: load };
}
