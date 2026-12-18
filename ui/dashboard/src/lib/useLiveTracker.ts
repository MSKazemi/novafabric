/**
 * React wrapper around the `freshness` reducer: holds a `LiveTracker`. The data
 * hook that owns a live list dispatches the stream and reload events;
 * `FreshnessIndicator` renders the result (and owns the clock tick, so ageing
 * "last updated …" re-renders only the indicator, never the whole list). Only
 * those events say the server is unreachable, never `navigator.onLine`.
 */
import { useReducer, type Dispatch } from 'react';
import { INITIAL_LIVE_TRACKER, reduceLive, type LiveEvent, type LiveTracker } from './freshness';

export function useLiveTracker(): [LiveTracker, Dispatch<LiveEvent>] {
  return useReducer(reduceLive, INITIAL_LIVE_TRACKER);
}
