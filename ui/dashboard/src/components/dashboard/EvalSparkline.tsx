import { relativeTime } from '../../lib/time';

export interface EvalHistoryEntry {
  eval_id: string;
  suite_name: string;
  passed: boolean;
  score: number | null;
  run_at: string;
}

interface EvalSparklineProps {
  history: EvalHistoryEntry[];
  maxBars?: number;
}

export default function EvalSparkline({ history, maxBars = 10 }: EvalSparklineProps) {
  if (history.length === 0) return null;

  // API returns newest-first; slice to maxBars then reverse to oldest-left order
  const recent = history.slice(0, maxBars).reverse();
  // Pad left with null placeholders so chart always fills maxBars slots
  const padded: (EvalHistoryEntry | null)[] = [
    ...Array<null>(Math.max(0, maxBars - recent.length)).fill(null),
    ...recent,
  ];

  const barW = 8;
  const gap = 2;
  const svgW = maxBars * (barW + gap) - gap;
  const svgH = 32;

  const passed = recent.filter((e) => e.passed).length;

  return (
    <svg
      width={svgW}
      height={svgH}
      role="img"
      aria-label={`Eval trend sparkline: ${passed} passed, ${recent.length - passed} failed`}
      style={{ display: 'block', flexShrink: 0 }}
    >
      {padded.map((entry, i) => {
        const x = i * (barW + gap);
        // var(--color-bg-raised) for no-data: matches the neutral surface in the asset table
        let fill = 'var(--color-bg-raised)';
        let titleText = 'No data';
        if (entry) {
          fill = entry.passed
            ? 'var(--color-status-success)'
            : 'var(--color-status-failure)';
          titleText = `Suite: ${entry.suite_name} · ${entry.passed ? 'Pass' : 'Fail'} · ${relativeTime(entry.run_at)}`;
        }
        return (
          <g key={i}>
            <title>{titleText}</title>
            <rect x={x} y={0} width={barW} height={svgH} fill={fill} rx={1} />
            {/* The bars are equally tall, so a cross tells a failed run without the colour. */}
            {entry && !entry.passed && (
              <path
                data-mark="failed"
                d={`M${x + 1.5} ${svgH / 2 - 2.5}l5 5m0 -5l-5 5`}
                stroke="var(--color-bg)"
                strokeWidth={1.5}
                strokeLinecap="round"
              />
            )}
          </g>
        );
      })}
    </svg>
  );
}
