/**
 * How long one user action takes in a real browser, for the mocked gate
 * (browser-budget.spec.ts) and for the measurement on a real `nova serve`
 * (tests/live/dashboard-perf.spec.ts). One implementation, so that the two
 * mean the same thing by the same word.
 *
 * Input is real browser input (through the DevTools Protocol), never
 * `element.click()`: only trusted events have an interaction id.
 */
import { spawnSync } from 'node:child_process';
import { cpus, loadavg, platform, release, totalmem } from 'node:os';
import { fileURLToPath } from 'node:url';
import type { Page } from '@playwright/test';
import { slowestInteraction, type EventTiming } from '../../live/perf-report';
import { settle } from './scale';

/** The lowest `durationThreshold` the Event Timing API accepts. */
export const EVENT_FLOOR_MS = 16;
export const STEP_TIMEOUT = 120_000;

export interface PerfWindow {
  __perf: {
    events: EventTiming[];
    longTasks: Array<{ start: number; duration: number }>;
    lastInput: number;
    frames: number[];
    recording: boolean;
  };
}

/** Before the page's own scripts: collect event timings, long tasks and the last input's time. */
export async function instrument(page: Page): Promise<void> {
  await page.addInitScript((floor) => {
    const perf: PerfWindow['__perf'] = { events: [], longTasks: [], lastInput: 0, frames: [], recording: false };
    (window as unknown as PerfWindow).__perf = perf;
    new PerformanceObserver((list) => {
      for (const e of list.getEntries()) {
        perf.events.push({ id: (e as unknown as { interactionId?: number }).interactionId ?? 0, duration: e.duration });
      }
    }).observe({ type: 'event', durationThreshold: floor, buffered: true } as PerformanceObserverInit);
    new PerformanceObserver((list) => {
      for (const e of list.getEntries()) perf.longTasks.push({ start: e.startTime, duration: e.duration });
    }).observe({ type: 'longtask', buffered: true });
    for (const type of ['pointerdown', 'keydown']) {
      window.addEventListener(type, (e) => { perf.lastInput = e.timeStamp; }, { capture: true, passive: true });
    }
  }, EVENT_FLOOR_MS);
}

/** What must be on the page: an element matching `css`, with `text` in it when given. */
export interface Shown {
  css: string;
  text?: string;
}

/** What a user would see when a result does not come: for the message of a wait that ended. */
async function onScreen(page: Page): Promise<string> {
  const seen = await page.evaluate(() => {
    const texts = (css: string) => Array.from(document.querySelectorAll<HTMLElement>(css))
      .map((el) => (el.textContent ?? '').replace(/\s+/g, ' ').trim().slice(0, 120)).filter(Boolean);
    return {
      query: window.location.search,
      typed: Array.from(document.querySelectorAll<HTMLInputElement>('input[type="search"]')).map((el) => el.value),
      alerts: texts('[role="alert"]'),
      runRows: document.querySelectorAll('[data-run-row]').length,
      main: texts('main').map((t) => t.slice(0, 80)),
    };
  }).catch((e: unknown) => ({ unreadable: String(e).split('\n')[0] }));
  return JSON.stringify(seen);
}

/**
 * The time (`performance.now()`) of the first animation frame on which `shown` holds. When it
 * never does, the error names what was awaited (and `during` which action) and what is on the
 * page: a bare timeout cannot tell a list that did not load from a search for the wrong text.
 */
export async function firstFrameWith(page: Page, shown: Shown, during = 'opening the page', timeout = STEP_TIMEOUT): Promise<number> {
  try {
    const handle = await page.waitForFunction(
      ({ css, text }) => Array.from(document.querySelectorAll(css)).some((el) => !text || (el.textContent ?? '').includes(text))
        && performance.now(),
      shown,
      { polling: 'raf', timeout },
    );
    return (await handle.jsonValue()) as number;
  } catch (e) {
    throw new Error(`${during}: no ${shown.css}${shown.text ? ` with "${shown.text}"` : ''} (${String(e).split('\n')[0]}); on the page: ${await onScreen(page)}`);
  }
}

export interface ActionTimes {
  /** The slowest interaction, input to next paint (Event Timing API). Does not wait for the server. */
  delay: number;
  /** The longest main-thread task until the result was shown; 0 when none reached 50 ms. */
  longestTask: number;
  /** Last input to the first frame with the result; null when no result was named. */
  untilShown: number | null;
}

/** One user action on an `instrument`ed page: `act` sends real input, `shown` is its result. */
export async function timeAction(page: Page, name: string, act: () => Promise<void>, shown?: Shown): Promise<ActionTimes> {
  await settle(page);
  const before = await page.evaluate(() => {
    const { __perf: perf } = window as unknown as PerfWindow;
    perf.events.length = 0;
    perf.lastInput = 0;
    return performance.now();
  });
  await act();
  const shownAt = shown ? await firstFrameWith(page, shown, name) : null;
  await settle(page);
  await page.waitForTimeout(150); // event entries are delivered after the paint they measure
  const seen = await page.evaluate((since) => {
    const { __perf: perf } = window as unknown as PerfWindow;
    return {
      events: perf.events,
      lastInput: perf.lastInput,
      longest: Math.max(0, ...perf.longTasks.filter((t) => t.start + t.duration >= since).map((t) => t.duration)),
    };
  }, before);
  if (seen.lastInput === 0) throw new Error(`${name}: the page received no input`);
  return {
    delay: slowestInteraction(seen.events, EVENT_FLOOR_MS).ms,
    longestTask: seen.longest,
    untilShown: shownAt === null ? null : shownAt - seen.lastInput,
  };
}

/** What a time depends on: the commit and the machine. The browser is the caller's to name. */
export function machineFacts(): Record<string, unknown> {
  const repo = fileURLToPath(new URL('../../../../..', import.meta.url));
  return {
    commit: spawnSync('git', ['-C', repo, 'rev-parse', 'HEAD'], { encoding: 'utf8' }).stdout?.trim() || 'unknown',
    cpu: cpus()[0]?.model.trim(),
    threads: cpus().length,
    memoryGB: Math.round(totalmem() / 1e9),
    os: `${platform()} ${release()}`,
    node: process.version,
    loadAverage: loadavg().map((n) => Math.round(n * 10) / 10),
  };
}
