/**
 * Arithmetic and text of the dashboard performance report (dashboard-perf.spec.ts).
 * No browser and no clock here, so tests/unit/perf-report.test.ts can check it.
 *
 * There is no pass mark in this file on purpose: the project has set no budget for
 * interaction delay, frame rate or response bytes, so the report prints numbers only.
 */

/** Which end of a metric is the bad one; "p95" always looks at that end. */
export type Worse = 'higher' | 'lower';

export interface Sample {
  metric: string;
  unit: string;
  worse: Worse;
  value: number;
}

export interface NotRun {
  what: string;
  reason: string;
}

export interface Summary {
  metric: string;
  unit: string;
  worse: Worse;
  n: number;
  median: number;
  /** 95% of the samples are this good or better. With fewer than 20 samples it is the worst one. */
  p95: number;
  worst: number;
  samples: number[];
}

/** Nearest-rank percentile of `values`, `p` in (0, 100]. */
export function percentile(values: readonly number[], p: number): number {
  if (values.length === 0) throw new Error('percentile of no samples');
  if (!(p > 0 && p <= 100)) throw new Error(`percentile must be in (0, 100], got ${p}`);
  const sorted = [...values].sort((a, b) => a - b);
  return sorted[Math.ceil((p / 100) * sorted.length) - 1];
}

/** Middle value; the mean of the two middle ones for an even count. */
export function median(values: readonly number[]): number {
  if (values.length === 0) throw new Error('median of no samples');
  const sorted = [...values].sort((a, b) => a - b);
  const mid = sorted.length >> 1;
  return sorted.length % 2 === 1 ? sorted[mid] : (sorted[mid - 1] + sorted[mid]) / 2;
}

const round = (n: number) => Math.round(n * 10) / 10;

/** One summary per metric, in the order the metrics first appear. */
export function summarize(samples: readonly Sample[]): Summary[] {
  const groups = new Map<string, Sample[]>();
  for (const s of samples) {
    if (!Number.isFinite(s.value)) throw new Error(`${s.metric}: sample is not a number (${s.value})`);
    const group = groups.get(s.metric);
    if (!group) groups.set(s.metric, [s]);
    else if (group[0].unit !== s.unit || group[0].worse !== s.worse) {
      throw new Error(`${s.metric}: samples disagree on unit or direction`);
    } else group.push(s);
  }
  return [...groups.values()].map((group) => {
    const { metric, unit, worse } = group[0];
    const values = group.map((s) => s.value);
    // For "lower is worse" the bad tail is at the bottom: mirror, take the rank, mirror back.
    const sign = worse === 'higher' ? 1 : -1;
    const tail = (p: number) => sign * percentile(values.map((v) => sign * v), p);
    return {
      metric, unit, worse,
      n: values.length,
      median: round(median(values)),
      p95: round(tail(95)),
      worst: round(tail(100)),
      samples: values.map(round),
    };
  });
}

export interface FrameStats {
  fps: number;
  p95FrameMs: number;
  longestFrameMs: number;
}

/** Frame rate from `requestAnimationFrame` timestamps (ms). */
export function frameStats(timestamps: readonly number[]): FrameStats {
  if (timestamps.length < 3) throw new Error(`too few frames to measure (${timestamps.length})`);
  const gaps = timestamps.slice(1).map((t, i) => t - timestamps[i]);
  const total = timestamps[timestamps.length - 1] - timestamps[0];
  if (total <= 0) throw new Error('frame timestamps do not advance');
  return {
    fps: (gaps.length * 1000) / total,
    p95FrameMs: percentile(gaps, 95),
    longestFrameMs: Math.max(...gaps),
  };
}

export interface EventTiming {
  /** `PerformanceEventTiming.interactionId`; 0 = not part of an interaction. */
  id: number;
  duration: number;
}

/**
 * The slowest interaction of one user action (a click, or typing a word), as INP takes
 * it for a page with fewer than 50 interactions: the longest event of each interaction,
 * then the longest interaction. The browser reports no event under its 16 ms floor, so
 * an action without an entry is `floor`, an upper bound and not a measurement.
 */
export function slowestInteraction(events: readonly EventTiming[], floor: number): { ms: number; belowFloor: boolean } {
  const durations = events.filter((e) => e.id > 0).map((e) => e.duration);
  if (durations.length === 0) return { ms: floor, belowFloor: true };
  return { ms: Math.max(...durations), belowFloor: false };
}

/** Every expected metric without a sample, so that a missing number is never silent. */
export function missingMetrics(expected: readonly string[], samples: readonly Sample[]): NotRun[] {
  const have = new Set(samples.map((s) => s.metric));
  return expected.filter((m) => !have.has(m)).map((m) => ({ what: m, reason: 'no sample was recorded; see the failures' }));
}

/** What one page has asked for and received, from the events of its DevTools session. */
export class RequestLedger {
  /** Answers received over the network, redirects included. */
  requests = 0;
  /** Their size, headers included. */
  bytes = 0;
  private readonly open = new Map<string, string>();
  private readonly cached = new Set<string>();

  started(id: string, url: string): void {
    this.open.set(id, url);
  }

  redirected(received: number): void {
    this.count(received);
  }

  fromCache(id: string): void {
    this.cached.add(id);
  }

  /** A stream does not end, so nothing waits for it and it is not counted. */
  isStream(id: string): void {
    this.open.delete(id);
  }

  /** False when `id` is not open: a stream, or a request from before the count. */
  ended(id: string, received: number): boolean {
    if (!this.open.delete(id)) return false;
    if (!this.cached.has(id)) this.count(received);
    return true;
  }

  /** The requests for `url` have ended, and this session was not told. Nothing received: from the cache. */
  endedElsewhere(url: string, received: number): void {
    for (const [id, its] of [...this.open]) {
      if (its !== url) continue;
      if (received === 0) this.fromCache(id);
      this.ended(id, received);
    }
  }

  openUrls(): string[] {
    return [...new Set(this.open.values())];
  }

  private count(received: number): void {
    this.requests += 1;
    this.bytes += received;
  }
}

export interface Spread {
  metric: string;
  unit: string;
  worse: Worse;
  /** One entry for each run that measured it, in the order of the runs. */
  medians: number[];
  p95s: number[];
  /** The bad end over every sample of every run. */
  worst: number;
}

/**
 * The same measurement taken several times: how far the runs are apart. One run says
 * nothing about that, so no budget can be set from one. A metric that a run did not
 * measure has fewer entries than there are runs.
 */
export function spread(runs: ReadonlyArray<readonly Summary[]>): Spread[] {
  const all = new Map<string, Spread>();
  for (const s of runs.flat()) {
    const of = all.get(s.metric);
    if (!of) {
      all.set(s.metric, { metric: s.metric, unit: s.unit, worse: s.worse, medians: [s.median], p95s: [s.p95], worst: s.worst });
      continue;
    }
    if (of.unit !== s.unit || of.worse !== s.worse) throw new Error(`${s.metric}: runs disagree on unit or direction`);
    of.medians.push(s.median);
    of.p95s.push(s.p95);
    of.worst = s.worse === 'higher' ? Math.max(of.worst, s.worst) : Math.min(of.worst, s.worst);
  }
  return [...all.values()];
}

const number = (n: number) => n.toLocaleString('en-US', { maximumFractionDigits: 1 });

export function toTable(summaries: readonly Summary[], notRun: readonly NotRun[]): string {
  const lines = [
    '| Metric | Unit | n | Median | p95 (bad end) | Worst |',
    '|---|---|---:|---:|---:|---:|',
    ...summaries.map((s) => `| ${s.metric} | ${s.unit} | ${s.n} | ${number(s.median)} | ${number(s.p95)} | ${number(s.worst)} |`),
  ];
  if (notRun.length > 0) {
    lines.push('', 'NOT_RUN (no result; not a pass):', ...notRun.map((n) => `- ${n.what}: ${n.reason}`));
  }
  return lines.join('\n');
}

export function spreadTable(rows: readonly Spread[]): string {
  const list = (values: readonly number[]) => values.map(number).join(' · ');
  return [
    '| Metric | Unit | Runs | Median of each run | p95 of each run (bad end) | Worst sample |',
    '|---|---|---:|---:|---:|---:|',
    ...rows.map((r) => `| ${r.metric} | ${r.unit} | ${r.medians.length} | ${list(r.medians)} | ${list(r.p95s)} | ${number(r.worst)} |`),
  ].join('\n');
}
