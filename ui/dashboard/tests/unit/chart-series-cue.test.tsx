/**
 * Chart series are told apart by more than their colour (WCAG 1.4.1): a line has
 * its own dash and point shape, a bar its own hatch, and the legend shows the
 * same mark. The first series stays solid.
 */
import { cleanup, render } from '@testing-library/react';
import { afterEach, expect, it } from 'vitest';

import ReportChart, { type ReportChartSpec } from '@/components/dashboard/ReportChart';
import WidgetChart from '@/components/dashboard/dashboards/WidgetChart';
import type { ChartModel } from '@/components/dashboard/dashboards/model';
import { SeriesSwatch, seriesDash } from '@/components/ui/chartSeries';

afterEach(cleanup);

const NAMES = ['one', 'two', 'three', 'four', 'five', 'six'];
const model: ChartModel = {
  absent: 0, ambiguous: false,
  categories: ['a', 'b'],
  series: NAMES.map((name, i) => ({ name, points: [{ x: 'a', y: i + 1, row: {} }, { x: 'b', y: i + 2, row: {} }] })),
};

const distinct = (values: unknown[]) => new Set(values).size;

it('gives each line its own dash and each line point its own shape', () => {
  const { container } = render(<WidgetChart model={model} kind="line" label="runs" />);
  const lines = [...container.querySelectorAll('polyline')];
  expect(lines).toHaveLength(6);
  expect(distinct(lines.map((l) => l.getAttribute('stroke-dasharray')))).toBe(6);
  expect(lines[0].getAttribute('stroke-dasharray')).toBeNull();

  const points = [...container.querySelectorAll('[data-series-point]')];
  expect(points).toHaveLength(12);
  const shape = (el: Element) => `${el.tagName}:${(el.getAttribute('d') ?? '').replace(/[-\d. ]/g, '')}:${el.getAttribute('fill') === 'var(--color-bg-raised)'}`;
  expect(distinct(points.filter((_, i) => i % 2 === 0).map(shape))).toBe(6);
  // The point still carries its value for the pointer.
  expect(points[0].querySelector('title')?.textContent).toBe('a · one: 1');
});

it('hatches every bar series but the first, each in its own way', () => {
  const { container } = render(<WidgetChart model={model} kind="bar" label="runs" />);
  const bars = [...container.querySelectorAll('rect')].filter((r) => r.querySelector('title'));
  const fills = bars.map((r) => r.getAttribute('fill')!);
  expect(distinct(fills)).toBe(6);
  expect(fills[0]).toBe('var(--color-edge-consumed)');
  for (const fill of new Set(fills.slice(1).filter((f) => f.startsWith('url(')))) {
    const id = fill.slice(5, -1);
    expect(container.querySelector(`pattern[id="${id}"]`)).not.toBeNull();
  }
  expect(fills.filter((f) => f.startsWith('url('))).toHaveLength(10);
});

it('uses the same marks in a report chart and its legend', () => {
  const spec: ReportChartSpec = {
    kind: 'multi-line', x: 'day', y: ['ok', 'failed'], colors: ['#111', '#222'], title: 'runs', requires_filters: [],
  };
  const rows = [{ day: '1', ok: 2, failed: 1 }, { day: '2', ok: 3, failed: 0 }];
  const { container } = render(<ReportChart spec={spec} rows={rows} filters={{}} />);
  const chart = [...container.querySelectorAll('svg[role="img"] polyline')];
  expect(chart.map((l) => l.getAttribute('stroke-dasharray'))).toEqual([null, seriesDash(1)]);
  const legend = [...container.querySelectorAll('svg[data-series-swatch] line')];
  expect(legend.map((l) => l.getAttribute('stroke-dasharray'))).toEqual([null, seriesDash(1)]);
});

it('keeps the hatch ids of two swatches apart', () => {
  const { container } = render(<><SeriesSwatch kind="bar" index={1} color="#111" /><SeriesSwatch kind="bar" index={1} color="#222" /></>);
  const ids = [...container.querySelectorAll('pattern')].map((p) => p.id);
  expect(distinct(ids)).toBe(2);
});
