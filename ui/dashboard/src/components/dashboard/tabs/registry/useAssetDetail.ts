/**
 * The detail (spec and recent eval results) of the one asset the Registry
 * browser shows: one request when the selection or the list revision changes.
 */
import { useEffect, useState } from 'react';
import { api } from '../../../../lib/api';
import type { AssetDetail } from '../../../../lib/api';
import { readFailureText } from '../../../../lib/capabilityState';

export interface AssetDetailState {
  /** Set only for the asset asked for, never for a previous selection. */
  detail: AssetDetail | null;
  error: string | null;
}

interface Answer extends AssetDetailState {
  id: string;
}

export function useAssetDetail(assetId: string | null, revision: number): AssetDetailState {
  const [answer, setAnswer] = useState<Answer | null>(null);

  useEffect(() => {
    if (assetId === null) return;
    let stale = false;
    api.getAsset(assetId)
      .then((detail) => { if (!stale) setAnswer({ id: assetId, detail, error: null }); })
      .catch((e: unknown) => { if (!stale) setAnswer({ id: assetId, detail: null, error: readFailureText(e) }); });
    return () => { stale = true; };
  }, [assetId, revision]);

  return answer !== null && answer.id === assetId ? answer : { detail: null, error: null };
}
