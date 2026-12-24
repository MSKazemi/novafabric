import { useEffect, useState } from 'react';

/** Width the dashboard's charts are drawn at where there is room for it. */
export const CHART_WIDTH = 640;
const MIN_WIDTH = 240;

/**
 * Drawing width of an SVG chart that fills its container. In a narrower container the
 * chart is drawn narrower, not scaled down: scaling made the axis text about 4 px on a phone.
 */
export function useChartWidth(): { ref: (el: HTMLElement | null) => void; W: number } {
  // The element is state: a chart can mount after its card, when its rows arrive.
  const [el, ref] = useState<HTMLElement | null>(null);
  const [W, setW] = useState(CHART_WIDTH);
  useEffect(() => {
    if (!el || typeof ResizeObserver === 'undefined') return;
    const ro = new ResizeObserver((entries) => {
      const width = entries[0]?.contentRect.width ?? 0;
      if (width > 0) setW(Math.min(CHART_WIDTH, Math.max(MIN_WIDTH, Math.round(width))));
    });
    ro.observe(el);
    return () => ro.disconnect();
  }, [el]);
  return { ref, W };
}

/** Characters of 9 px text that fit each of `count` labels under a plot `plotW` wide. */
export function labelChars(plotW: number, count: number, max: number): number {
  return Math.max(5, Math.min(max, Math.floor(plotW / Math.max(count, 1) / 5.6)));
}
