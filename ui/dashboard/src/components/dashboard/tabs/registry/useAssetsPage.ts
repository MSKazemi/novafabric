/**
 * Data layer for the Registry tab: offset/limit asset paging with load-more.
 * A page is one list request; asset detail is read on selection
 * (`useAssetDetail`), never per listed asset.
 *
 * Extracted from the former RegistryTab monolith. The loaded list is bounded
 * to `REGISTRY_ASSETS_MAX` assets: at the cap Load more stops (`capped`).
 * Stays a bespoke hook rather than adopting `usePaginatedQuery` because
 * refresh() must also clear the row selection.
 */
import { useState, useEffect, useCallback, useRef, type Dispatch, type SetStateAction } from 'react';
import { api } from '../../../../lib/api';
import type { AssetSummary } from '../../../../lib/api';
import { REGISTRY_ASSETS_MAX, appendBounded, isAtCap } from '../../../../lib/boundedList';
import { readFailureText } from '../../../../lib/capabilityState';
import { isRefusal } from '../../../../lib/freshness';

const PAGE_SIZE = 50;

export interface AssetsPageState {
  assets: AssetSummary[] | null;
  /** Counts the list reloads; detail read before the latest one is out of date. */
  revision: number;
  error: string | null;
  totalAssets: number;
  hasMore: boolean;
  /** The list holds `listMax` assets; no further page is loaded. */
  capped: boolean;
  /** The named in-memory maximum (`REGISTRY_ASSETS_MAX`). */
  listMax: number;
  loadingMore: boolean;
  refresh: () => Promise<void>;
  loadMore: () => Promise<void>;
  selectedIds: Set<string>;
  setSelectedIds: Dispatch<SetStateAction<Set<string>>>;
}

export function useAssetsPage({
  refreshTick,
  onCountChange,
}: {
  refreshTick: number;
  onCountChange?: (n: number | undefined) => void;
}): AssetsPageState {
  const [assets, setAssets] = useState<AssetSummary[] | null>(null);
  const [revision, setRevision] = useState(0);
  const [error, setError] = useState<string | null>(null);
  const [selectedIds, setSelectedIds] = useState<Set<string>>(new Set());

  // Pagination state (load-more pattern)
  const [loadedOffset, setLoadedOffset] = useState(0);
  const [totalAssets, setTotalAssets] = useState(0);
  const [hasMore, setHasMore] = useState(false);
  const [loadingMore, setLoadingMore] = useState(false);

  const onCountChangeRef = useRef(onCountChange);
  useEffect(() => { onCountChangeRef.current = onCountChange; }, [onCountChange]);

  // Counts the refusals: an answer to a request sent before one must not bring the assets back.
  const refusals = useRef(0);
  const _loadPage = useCallback(async (offset: number, replace: boolean) => {
    const sentAt = refusals.current;
    try {
      const r = await api.listAssets({ limit: PAGE_SIZE, offset });
      if (sentAt !== refusals.current) return;
      if (replace) {
        setAssets(r.assets);
        setSelectedIds(new Set());
        setRevision(n => n + 1);
      } else {
        setAssets(prev => appendBounded(prev, r.assets, REGISTRY_ASSETS_MAX).items);
      }
      setTotalAssets(r.total);
      setHasMore(r.has_more);
      setLoadedOffset(offset + r.assets.length);
      onCountChangeRef.current?.(r.total);
    } catch (e) {
      if (sentAt !== refusals.current) return;
      if (isRefusal(e)) {
        refusals.current++;
        setAssets(null);
        setSelectedIds(new Set());
        setTotalAssets(0);
        setHasMore(false);
        setLoadedOffset(0);
        onCountChangeRef.current?.(undefined);
      }
      setError(readFailureText(e));
    }
  }, []); // onCountChange intentionally excluded — accessed via ref

  const refresh = useCallback(async () => {
    setError(null);
    setLoadedOffset(0);
    await _loadPage(0, true);
  }, [_loadPage]);

  const capped = isAtCap(assets, REGISTRY_ASSETS_MAX);

  const loadMore = useCallback(async () => {
    if (!hasMore || loadingMore || capped) return;
    setLoadingMore(true);
    try {
      await _loadPage(loadedOffset, false);
    } finally {
      setLoadingMore(false);
    }
  }, [hasMore, loadingMore, capped, _loadPage, loadedOffset]);

  useEffect(() => { refresh(); }, [refresh, refreshTick]);

  return {
    assets, revision, error, totalAssets,
    hasMore: hasMore && !capped, capped, listMax: REGISTRY_ASSETS_MAX, loadingMore,
    refresh, loadMore, selectedIds, setSelectedIds,
  };
}
