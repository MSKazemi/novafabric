/**
 * The Drift view of the Diff tab (experimental): the `nova drift` lines to copy, and the drift
 * alerts the server has recorded. The server computes no drift, so nothing here does either:
 * each comparison is `nova drift collect` into a file and one command that reads the file.
 * No threshold has a default: it is the reader's policy, as it is for the commands.
 */
import type { AlertOutcome, AlertRow } from './api';
import { novaCommand, pathWord, placeholder, type CommandOption, type CommandWord } from './shell';

export interface DriftStep {
  line: string;
  /** The fields that are still empty, by their labels; a line is copied only with none. */
  missing: string[];
}

export interface PairInput { baseline: string; candidate: string; capsules: string; threshold: string }

export interface PeriodInput {
  /** A metric of the capsules, or `score` for the eval score named by `score`. */
  dimension: string;
  score: string;
  statistic: 'psi' | 'ks';
  baselineSince: string;
  baselineUntil: string;
  since: string;
  until: string;
  threshold: string;
  capsules: string;
}

export interface LowScoreInput { metric: string; threshold: string; since: string; until: string; capsules: string }

/** The metrics `nova drift collect --emit detect` samples, besides an eval score. */
export const DIMENSIONS = ['cost', 'prompt-tokens', 'completion-tokens', 'total-tokens', 'latency', 'model-calls'] as const;

const THRESHOLD = 'Threshold (a number)';

/** Collects the words of one line, noting each value that is not there. */
function gaps() {
  const missing: string[] = [];
  const need = (label: string, value: string, name: string): CommandWord => {
    if (value.trim()) return value.trim();
    missing.push(label);
    return placeholder(name);
  };
  return {
    missing,
    need,
    path(value: string): CommandWord {
      if (!value.trim()) missing.push('Capsule directory');
      return pathWord(value.trim());
    },
    number(value: string): CommandWord {
      const given = value.trim();
      if (given && Number.isFinite(Number(given))) return given;
      missing.push(THRESHOLD);
      return placeholder('threshold');
    },
  };
}

/** `--json` comes last in every line, so a gap is never last and stays quoted before the `>`. */
function collect(options: CommandOption[], file: string, missing: string[]): DriftStep {
  return { line: `${novaCommand('nova drift collect', { options: [...options, '--json'] })} > ${file}`, missing };
}

/** The second line of a pair reads the file of the first: it has no value of the reader's. */
const read = (line: string): DriftStep => ({ line, missing: [] });

export function pairSteps(input: PairInput): { measure: DriftStep[]; cause: DriftStep[] } {
  const measure = gaps();
  const directory = measure.path(input.capsules);
  const measured: CommandOption[] = [
    ['--run', measure.need('Candidate run', input.candidate, 'candidate_run_id')],
    ['--baseline-run', measure.need('Baseline run', input.baseline, 'baseline_run_id')],
    ['--threshold', measure.number(input.threshold)],
  ];
  // Named in the order of the form, which is not the order of the line.
  const order = ['Candidate run', 'Baseline run', 'Capsule directory', THRESHOLD];
  const missing = order.filter((label) => measure.missing.includes(label));

  const cause = gaps();
  const compared: CommandOption[] = [
    ['--run', cause.need('Candidate run', input.candidate, 'candidate_run_id')],
    ['--baseline-run', cause.need('Baseline run', input.baseline, 'baseline_run_id')],
  ];
  return {
    measure: [
      collect([['--capsules', directory], ['--emit', 'fingerprint'], ...measured], 'fingerprint.json', missing),
      read(novaCommand('nova drift fingerprint', { args: ['fingerprint.json'] })),
    ],
    cause: [
      // Read from the lineage store, so no capsule directory and no threshold.
      collect([['--emit', 'root-cause'], ...compared], 'root-cause.json', cause.missing),
      read(novaCommand('nova drift root-cause', { args: ['root-cause.json'] })),
    ],
  };
}

/** `SINCE..UNTIL` as the command reads it, either side may be empty; null when both are. */
function period(since: string, until: string): string | null {
  return since.trim() || until.trim() ? `${since.trim()}..${until.trim()}` : null;
}

export function periodSteps(input: PeriodInput): DriftStep[] {
  const g = gaps();
  let dimension: CommandWord = input.dimension;
  if (input.dimension === 'score') {
    dimension = input.score.trim() ? `score:${input.score.trim()}` : g.need('Score name', '', 'score:name');
  }
  const bounded = (label: string, since: string, until: string): CommandWord =>
    period(since, until) ?? g.need(label, '', 'since..until');
  const baseline = bounded('Baseline period', input.baselineSince, input.baselineUntil);
  const window = bounded('Later period', input.since, input.until);
  const directory = g.path(input.capsules);
  const threshold = g.number(input.threshold);
  return [
    collect([
      ['--capsules', directory], ['--emit', 'detect'], ['--dimension', dimension], ['--baseline', baseline],
      ['--window', window], ['--statistic', input.statistic], ['--threshold', threshold],
    ], 'drift.json', g.missing),
    read(novaCommand('nova drift detect', { args: ['drift.json'] })),
  ];
}

export function lowScoreSteps(input: LowScoreInput): DriftStep[] {
  const g = gaps();
  const metric = g.need('Score name', input.metric, 'score_name');
  const directory = g.path(input.capsules);
  const threshold = g.number(input.threshold);
  const window = period(input.since, input.until);
  return [
    collect([
      ['--capsules', directory], window !== null && ['--window', window], ['--emit', 'silent-failure'],
      ['--quality-metric', metric], ['--threshold', threshold],
    ], 'runs.json', g.missing),
    read(novaCommand('nova drift silent-failure', { args: ['runs.json'] })),
  ];
}

export interface DriftAlert {
  id: string;
  /** NF-151 output drift or NF-152 behavioural drift; null when the subject does not say. */
  family: 'output' | 'behavioral' | null;
  metric: string;
  recordedAt: string;
  delivery: AlertOutcome;
}

/** The drift alerts among `rows`. `nova drift detect` names each `drift:<kind>:<metric>`. */
export function driftAlerts(rows: readonly AlertRow[]): DriftAlert[] {
  return rows.filter((row) => row.event_type === 'ops.drift.detected').map((row) => {
    const named = /^drift:(output|behavioral):(.+)$/s.exec(row.subject);
    return {
      id: row.id,
      family: (named?.[1] as 'output' | 'behavioral' | undefined) ?? null,
      metric: named?.[2] ?? row.subject,
      recordedAt: row.timestamp,
      delivery: row.outcome,
    };
  });
}
