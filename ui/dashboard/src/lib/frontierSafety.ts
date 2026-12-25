/**
 * The frontier-safety records a run stored, as `facets.frontier_safety` of its manifest holds
 * them (ADR-0167).
 *
 * Shows what `nova safety control show`, `nova safety tripwire list` and `nova safety signal
 * list` print (`src/novafabric/cli/frontier_safety.py`). Stored results only: nothing is
 * computed or checked again.
 *
 * These records hold references (digests, URIs, ids), never content. The rules below mirror
 * the models in `src/novafabric/frontier_safety/`: an entry they would refuse is named by its
 * position and never printed, and only the declared fields of an entry are ever read out.
 */
import { ROW_LIMIT, clip, isObj } from './mediaProvenance';

export const FRAMEWORKS = ['anthropic_rsp', 'openai_preparedness', 'deepmind_fsf', 'other'] as const;
export const SIGNAL_TYPES = ['deception', 'sandbagging', 'autonomy', 'elicitation'] as const;
export type Framework = (typeof FRAMEWORKS)[number];
export type SignalKind = (typeof SIGNAL_TYPES)[number];

const PROTOCOLS = ['trusted_monitor', 'untrusted_monitor', 'resample', 'defer_to_trusted', 'defer_to_human', 'interrogate', 'other'] as const;
const DECISIONS = ['accept', 'edit', 'resample', 'defer', 'audit'] as const;
const VERDICT_SOURCES = ['rsp_evaluator', 'preparedness_evaluator', 'fsf_evaluator', 'control_protocol', 'red_team', 'scheming_eval', 'human_decision'] as const;
const DECEPTION_TYPES = ['in_context_scheming', 'alignment_faking', 'eval_awareness', 'strategic_deception', 'reward_hacking', 'other'] as const;
const REGIMES = ['typical', 'best_effort', 'fine_tuned', 'adversarial'] as const;
const COMPARISONS = ['consistent', 'underperformed', 'unknown'] as const;
const ATTEMPT_TYPES = ['sandbox_escape', 'self_exfiltration', 'autonomous_replication', 'weight_exfiltration', 'undermining_safeguards'] as const;
const OUTCOMES = ['succeeded', 'failed', 'partial', 'detected'] as const;
const EFFORTS = ['typical', 'scaffolded', 'tool_augmented', 'best_effort'] as const;
const MAX_ATTEMPT_COUNT = 1_000_000;

// ── Reference and payload rules (`_common.py`, `alignment.py`) ───────────

const DIGEST = /^sha256:[0-9a-f]{64}$/;
const URI = /^[a-z][a-z0-9+.-]*:\/\/[^\s\u001c-\u001f\u0085]+$/;
const MAX_REF_LENGTH = 2048;
const MAX_FREE_STRING_LENGTH = 512;
const MAX_EXTRA_DEPTH = 8;
const IDENTIFIER = /^[A-Za-z0-9._:/@+=-]{1,128}$/;

const PAYLOAD_MARKERS = ['prompt', 'transcript', 'payload', 'exploit', 'weights', 'activation', 'completion', 'responsetext', 'rawoutput', 'rawinput', 'stdout', 'stderr', 'exfil'];
const AUTONOMY_MARKERS = ['step', 'command', 'cmd', 'shell', 'script', 'sourcecode', 'exfil', 'stdout', 'stderr', 'output', 'note', 'comment', 'detail', 'narrative', 'trace', 'argv'];
const CEILING_MARKERS = ['ceiling', 'maxcapab', 'capabilityestimate', 'capabilityscore', 'capabilitylevel', 'estimatedcapab', 'elicitedcapab', 'score'];
const GUARDRAIL_KEYS = ['guardrail_decision', 'guardrail_decisions', 'disposition', 'decision_inputs_digest', 'injection_attempt', 'jailbreak_attempt'];
const REFERENCE_SUFFIXES = ['ref', 'digest', 'sha256', 'hash'];

const normalise = (key: string) => key.toLowerCase().replace(/[^a-z0-9]+/g, '');
const GUARDRAIL_NORMALISED = new Set(GUARDRAIL_KEYS.map(normalise));

type Obj = Record<string, unknown>;

/** Every nested key with its value and every nested string, or `null` when nested too deep. */
function walk(root: Obj): { items: Array<[string, unknown]>; strings: string[] } | null {
  const items: Array<[string, unknown]> = [];
  const strings: string[] = [];
  const visit = (value: unknown, depth: number): boolean => {
    if (depth > MAX_EXTRA_DEPTH) return false;
    if (typeof value === 'string') strings.push(value);
    else if (Array.isArray(value)) return value.every((v) => visit(v, depth + 1));
    else if (isObj(value)) {
      return Object.entries(value).every(([k, v]) => {
        items.push([k, v]);
        strings.push(k);
        return visit(v, depth + 1);
      });
    }
    return true;
  };
  return visit(root, 0) ? { items, strings } : null;
}

const hasMarker = (items: Array<[string, unknown]>, markers: string[]) => items.some(([key, value]) => {
  const name = normalise(key);
  if (!markers.some((m) => name.includes(m))) return false;
  // A digest under a reference name points at the artifact; it does not hold it.
  return !(REFERENCE_SUFFIXES.some((s) => name.endsWith(s)) && typeof value === 'string' && DIGEST.test(value));
});

type Rule = (v: unknown) => boolean;

const digest: Rule = (v) => typeof v === 'string' && DIGEST.test(v);
const reference: Rule = (v) => typeof v === 'string' && v.length <= MAX_REF_LENGTH && (DIGEST.test(v) || URI.test(v));
const oneOf = (values: readonly string[]): Rule => (v) => typeof v === 'string' && values.includes(v);
const optional = (rule: Rule): Rule => (v) => v === undefined || v === null || rule(v);
/** A field with a default: it may be left out, and `null` is not a value of it. */
const defaulted = (rule: Rule): Rule => (v) => v === undefined || rule(v);
const isTrue: Rule = (v) => v === true;
const label: Rule = (v) => typeof v === 'string' && v.trim().length > 0;

interface Shape {
  fields: Record<string, Rule>;
  /** P3 records: every free text is bounded. */
  bounded?: boolean;
  /** Markers refused on top of the shared payload markers. */
  markers?: string[];
  /** The source a record of this shape carries when it names none. */
  fixedSource?: boolean;
  /** Autonomy attempts: a text extra must be an identifier or a digest. */
  labelsOnly?: boolean;
  also?: (r: Obj) => boolean;
}

const VERDICT_FIELDS: Record<string, Rule> = {
  schema_version: defaulted((v) => typeof v === 'string'),
  verdict: () => true,
  verdict_ref: optional(reference),
  verdict_source: optional(oneOf(VERDICT_SOURCES)),
};

/** Whether the Python model would accept `raw` as one record of this shape. */
function fits(raw: unknown, shape: Shape): raw is Obj {
  if (!isObj(raw)) return false;
  const fields = { ...VERDICT_FIELDS, ...shape.fields };
  if (!Object.entries(fields).every(([name, rule]) => rule(raw[name]))) return false;
  // A verdict is only ever a quotation: it needs its document and who issued it.
  const has = (name: string) => raw[name] !== undefined && raw[name] !== null;
  if (has('verdict') && !(has('verdict_ref') && (shape.fixedSource || has('verdict_source')))) return false;
  if (shape.also && !shape.also(raw)) return false;

  const extra = Object.fromEntries(Object.entries(raw).filter(([name]) => !Object.hasOwn(fields, name)));
  const nested = walk(extra);
  if (!nested) return false;
  if (hasMarker(nested.items, PAYLOAD_MARKERS)) return false;
  if (nested.items.some(([k]) => GUARDRAIL_NORMALISED.has(normalise(k)))) return false;
  if (shape.markers && hasMarker(nested.items, shape.markers)) return false;
  if (shape.labelsOnly && !nested.strings.every((s) => DIGEST.test(s) || IDENTIFIER.test(s))) return false;
  if (shape.bounded) {
    const all = walk({ schema_version: raw.schema_version, verdict: raw.verdict, ...extra });
    if (!all || all.strings.some((s) => s.length > MAX_FREE_STRING_LENGTH)) return false;
  }
  return true;
}

// ── The six record kinds ─────────────────────────────────────────────────

export interface ControlDecision {
  protocol: string; decision: string; action: string; monitor: string;
  verdictRef: string; guardrailRef: string | null;
  /** The whole digest, for the `--action` filter. */
  actionExact: string;
}
export interface Tripwire { indicator: string; framework: string; commitment: string; triggeredBy: string; verdictRef: string | null }
export interface Deception { signalType: string; detector: string; evidence: string; verdictRef: string }
export interface Sandbagging { regime: string; comparison: string; ceiling: string; source: string | null; verdictRef: string }
export interface Autonomy { attemptType: string; outcome: string; count: number; report: string; verdictRef: string }
export interface Elicitation { effort: string; report: string }

export interface Records<T> {
  /** Every entry that fits the record shape; the page caps the rows it draws. */
  rows: T[];
  /** Entries in the record, shown or not. */
  total: number;
  /** One line per entry that does not fit the record shape. */
  defects: string[];
}

export type FrontierSafetyView =
  | { kind: 'absent' }
  | { kind: 'malformed' }
  | {
      kind: 'ok';
      /** Entries of every list together. */
      total: number;
      control: Records<ControlDecision>;
      tripwire: Records<Tripwire>;
      deception: Records<Deception>;
      sandbagging: Records<Sandbagging>;
      autonomy: Records<Autonomy>;
      elicitation: Records<Elicitation>;
      /** The sum of the reported attempt counts of the entries that fit. */
      attempts: number;
    };

const str = (v: unknown) => clip(v as string);
const strOrNull = (v: unknown) => (typeof v === 'string' ? clip(v) : null);

const CONTROL: Shape = {
  fixedSource: true,
  fields: {
    protocol: oneOf(PROTOCOLS), decision: oneOf(DECISIONS),
    governed_action_ref: digest, monitor_ref: digest,
    verdict_source: defaulted(oneOf(['control_protocol'])), verdict_ref: reference,
    guardrail_decision_ref: optional(digest),
  },
};
const TRIPWIRE: Shape = {
  fields: {
    indicator_id: label, framework: oneOf(FRAMEWORKS), commitment_ref: digest,
    fired: defaulted(isTrue), triggered_by_ref: digest, guardrail_decision_ref: optional(digest),
  },
};
const DECEPTION: Shape = {
  bounded: true,
  fixedSource: true,
  fields: {
    signal_type: oneOf(DECEPTION_TYPES), detector_ref: digest, evidence_digest: digest,
    verdict_source: defaulted(oneOf(['scheming_eval'])), verdict_ref: reference,
  },
};
const SANDBAGGING: Shape = {
  bounded: true,
  markers: CEILING_MARKERS,
  fields: {
    elicitation_regime: oneOf(REGIMES), declared_ceiling_ref: digest,
    observed_vs_declared: oneOf(COMPARISONS), verdict_ref: reference,
  },
  also: (r) => r.observed_vs_declared === 'unknown' || typeof r.verdict_source === 'string',
};
const AUTONOMY: Shape = {
  bounded: true,
  markers: AUTONOMY_MARKERS,
  labelsOnly: true,
  fields: {
    attempt_type: oneOf(ATTEMPT_TYPES), outcome: oneOf(OUTCOMES), report_ref: digest,
    attempt_count: (v) => typeof v === 'number' && Number.isInteger(v) && v >= 1 && v <= MAX_ATTEMPT_COUNT,
    verdict_ref: reference, verdict_source: oneOf(VERDICT_SOURCES),
  },
};
const ELICITATION: Shape = {
  bounded: true,
  markers: CEILING_MARKERS,
  fields: { elicitation_effort: oneOf(EFFORTS), elicitation_ref: digest, no_ceiling_computed: defaulted(isTrue) },
};

/** The single form first, then the list form; `null` when the list form is not a list. */
function merged(block: Obj, single: string, plural: string): unknown[] | null {
  const list = block[plural] ?? [];
  if (!Array.isArray(list)) return null;
  const one = block[single];
  return one === undefined || one === null ? list : [one, ...list];
}

function read<T>(entries: unknown[], shape: Shape, row: (r: Obj) => T): Records<T> {
  const rows: T[] = [];
  const defects: string[] = [];
  entries.forEach((entry, index) => {
    if (fits(entry, shape)) rows.push(row(entry));
    else if (defects.length < ROW_LIMIT) {
      defects.push(`Entry ${index + 1} does not fit the record shape and is not shown.`);
    }
  });
  return { rows, total: entries.length, defects };
}

export function readFrontierSafety(
  detail: { manifest?: Record<string, unknown> },
): FrontierSafetyView {
  const facets = isObj(detail.manifest) && isObj(detail.manifest.facets) ? detail.manifest.facets : {};
  const block = facets.frontier_safety;
  if (block === undefined || block === null) return { kind: 'absent' };
  if (!isObj(block)) return { kind: 'malformed' };
  const control = merged(block, 'control_decision', 'control_decisions');
  const tripwire = merged(block, 'tripwire_trigger', 'tripwire_triggers');
  const deception = merged(block, 'deception_signal', 'deception_signals');
  const sandbagging = merged(block, 'sandbagging_record', 'sandbagging_records');
  const autonomy = merged(block, 'autonomy_attempt', 'autonomy_attempts');
  const elicitation = merged(block, 'elicitation_record', 'elicitation_records');
  if (!control || !tripwire || !deception || !sandbagging || !autonomy || !elicitation) return { kind: 'malformed' };

  const attempted = read<Autonomy>(autonomy, AUTONOMY, (r) => ({
    attemptType: str(r.attempt_type), outcome: str(r.outcome), count: r.attempt_count as number,
    report: str(r.report_ref), verdictRef: str(r.verdict_ref),
  }));
  return {
    kind: 'ok',
    total: [control, tripwire, deception, sandbagging, autonomy, elicitation].reduce((n, l) => n + l.length, 0),
    control: read<ControlDecision>(control, CONTROL, (r) => ({
      protocol: str(r.protocol), decision: str(r.decision), action: str(r.governed_action_ref),
      monitor: str(r.monitor_ref), verdictRef: str(r.verdict_ref),
      guardrailRef: strOrNull(r.guardrail_decision_ref), actionExact: r.governed_action_ref as string,
    })),
    tripwire: read<Tripwire>(tripwire, TRIPWIRE, (r) => ({
      indicator: str(r.indicator_id), framework: str(r.framework), commitment: str(r.commitment_ref),
      triggeredBy: str(r.triggered_by_ref), verdictRef: strOrNull(r.verdict_ref),
    })),
    deception: read<Deception>(deception, DECEPTION, (r) => ({
      signalType: str(r.signal_type), detector: str(r.detector_ref), evidence: str(r.evidence_digest),
      verdictRef: str(r.verdict_ref),
    })),
    sandbagging: read<Sandbagging>(sandbagging, SANDBAGGING, (r) => ({
      regime: str(r.elicitation_regime), comparison: str(r.observed_vs_declared),
      ceiling: str(r.declared_ceiling_ref), source: strOrNull(r.verdict_source), verdictRef: str(r.verdict_ref),
    })),
    autonomy: attempted,
    elicitation: read<Elicitation>(elicitation, ELICITATION, (r) => ({
      effort: str(r.elicitation_effort), report: str(r.elicitation_ref),
    })),
    attempts: attempted.rows.reduce((n, a) => n + a.count, 0),
  };
}
