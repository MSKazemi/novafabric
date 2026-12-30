/**
 * A second cue for chart series besides colour (WCAG 1.4.1): lines differ by dash
 * and point shape, bars by hatch. The first series stays solid. Built from
 * attributes inside the chart's own SVG, so an exported image keeps the cues.
 */
import { useId, type ReactNode } from 'react';

const DASHES = [undefined, '7 4', '2 3', '9 3 2 3', '14 4', '2 3 7 3'];

export function seriesDash(index: number): string | undefined {
  return DASHES[index % DASHES.length];
}

/** Hatch strokes on a 6×6 tile, one per series after the first. */
const HATCHES = ['M0 6L6 0', 'M0 3H6', 'M3 2v2M2 3h2', 'M3 0V6', 'M0 0L6 6M0 6L6 0'];

export function seriesFill(patternId: string, index: number, color: string): string {
  return index % (HATCHES.length + 1) === 0 ? color : `url(#${patternId}-${index % (HATCHES.length + 1)})`;
}

/** The `<defs>` for the bars of `colors.length` series. */
export function SeriesPatterns({ id, colors }: { id: string; colors: string[] }) {
  return (
    <defs>
      {colors.map((color, i) => {
        const hatch = i % (HATCHES.length + 1);
        if (hatch === 0) return null;
        return (
          <pattern key={i} id={`${id}-${hatch}`} width={6} height={6} patternUnits="userSpaceOnUse">
            <rect width={6} height={6} fill={color} />
            <path d={HATCHES[hatch - 1]} fill="none" stroke="var(--color-bg-raised)" strokeWidth={1.5} />
          </pattern>
        );
      })}
    </defs>
  );
}

/** A line point: circle, square, diamond, triangle, then hollow circle and square. */
export function SeriesPoint({ index, cx, cy, r, color, children }: {
  index: number; cx: number; cy: number; r: number; color: string; children?: ReactNode;
}) {
  const hollow = index % 6 >= 4;
  const paint = hollow
    ? { fill: 'var(--color-bg-raised)', stroke: color, strokeWidth: 2 }
    : { fill: color };
  const shape = hollow ? (index % 6) - 4 : index % 6;
  if (shape === 0) return <circle data-series-point cx={cx} cy={cy} r={r} {...paint}>{children}</circle>;
  const d = shape === 1
    ? `M${cx - r} ${cy - r}h${2 * r}v${2 * r}h${-2 * r}z`
    : shape === 2
      ? `M${cx} ${cy - r - 1}l${r + 1} ${r + 1}l${-r - 1} ${r + 1}l${-r - 1} ${-r - 1}z`
      : `M${cx} ${cy - r - 1}L${cx + r + 1} ${cy + r}H${cx - r - 1}z`;
  return <path data-series-point d={d} {...paint}>{children}</path>;
}

/** The legend mark of one series: the same dash or hatch as in the chart. */
export function SeriesSwatch({ kind, index, color }: { kind: 'line' | 'bar'; index: number; color: string }) {
  const id = useId().replace(/:/g, '');
  return (
    <svg data-series-swatch aria-hidden="true" width={16} height={8} viewBox="0 0 16 8" className="shrink-0">
      {kind === 'line' ? (
        <line x1={0} x2={16} y1={4} y2={4} stroke={color} strokeWidth={2} strokeDasharray={seriesDash(index)} />
      ) : (
        <>
          <SeriesPatterns id={id} colors={Array.from({ length: index + 1 }, () => color)} />
          <rect width={16} height={8} rx={1} fill={seriesFill(id, index, color)} />
        </>
      )}
    </svg>
  );
}
