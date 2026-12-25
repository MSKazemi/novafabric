/**
 * The records about people that a run stored in `facets.conversation` of its manifest: consent
 * receipts, decision-context receipts and accountability handoffs (ADR-0150).
 *
 * Shows what `nova consent show`, `nova hitl context show` and `nova hitl handoff list` print
 * (`src/novafabric/cli/consent.py`, `cli/hitl.py`). Stored values only: no digest, context root,
 * signature, turn or run binding is checked and no time is compared with today's.
 *
 * The rules below mirror the models in `src/novafabric/hitl/`: a record they would refuse is
 * never printed, and only the declared fields are ever read out. The turns of the thread are
 * checked, as two of the commands check them, and never shown.
 */
import { instant, readList, size, type Held } from './embodied';
import type { Records } from './frontierSafety';
import { clip, isObj } from './mediaProvenance';
import { shownRef } from './shownText';

/** Entries of one list that the models read. */
const MAX_RECORDS = 10_000;
/** Shown items drawn for one decision; a receipt may hold 1024. */
export const SHOWN_LIMIT = 20;

const DIGEST = /^sha256:[0-9a-f]{64}$/;
// The white space of Python is that of `\s` and these four controls and NEL.
const SPACE = /[\s\x1c-\x1f\x85]/;
const IDENTITY = /^(?:human|agent|system):[^\s\x1c-\x1f\x85]{3,}$/u;
const CODE = /^[a-z0-9][a-z0-9_.:-]{0,127}$/;
const CONSENT_ID = /^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$/;
const CONCEPT = /^[A-Za-z0-9][A-Za-z0-9._:/#-]{0,255}$/;
const RUN_ID = /^[A-Za-z0-9][A-Za-z0-9._:+-]{0,127}$/;
const SIGNATURE = /^(?:ed25519:[A-Za-z0-9_-]{86}|sha256:[0-9a-f]{64})$/;
const SIGNER_KEY = /^ed25519:[0-9a-f]{64}$/;
const FINGERPRINT = /^(?:human|agent):fp:([0-9a-f]{16,64})$/;
/** An added field under such a name is refused by every record model. */
const PAYLOAD_KEY = /content|text|prompt|response|completion|message|body|payload|raw|transcript|utterance/;

const CONSENT_FIELDS = ['consent_id', 'subject_ref', 'purpose', 'action', 'given_at', 'expiry', 'withdrawable', 'withdrawn_at', 'receipt_digest', 'turn_ref'];
const DECISION_FIELDS = ['turn_ref', 'shown_context', 'decision', 'reason', 'decided_by', 'context_root', 'decided_at', 'nf086_approval_ref'];
const HANDOFF_FIELDS = ['turn_ref', 'from_party', 'to_party', 'at', 'scope', 'reason', 'sig', 'signer', 'signer_key', 'run_id'];
const ITEM_FIELDS = ['item_kind', 'item_digest', 'rendered_at'];

type Obj = Record<string, unknown>;

// ── Field rules ──────────────────────────────────────────────────────────

/** The length the models count: characters, not UTF-16 units. */
const chars = (text: string) => Array.from(text).length;
const matches = (v: unknown, rule: RegExp): v is string => typeof v === 'string' && rule.test(v);
const absent = (v: unknown): v is null | undefined => v === undefined || v === null;

/** The instant of an ISO-8601 text. The models read a time with no offset, or a bare date, as UTC. */
function when(value: unknown): number | null {
  if (typeof value !== 'string') return null;
  const text = value.replace(/Z/g, '+00:00');
  return instant(text) ?? instant(`${text}+00:00`) ?? instant(`${text}T00+00:00`);
}

const timestamp = (v: unknown): v is string => typeof v === 'string' && chars(v) <= 64 && when(v) !== null;
/**
 * A pseudonymous ref. An `@` marks an e-mail address, which the models refuse. They read a stored ref
 * with another form of the `@`, so its record is shown and the ref is not (`shownRef`).
 */
const identity = (v: unknown): v is string => matches(v, IDENTITY) && chars(v) <= 512 && !v.includes('@');
const human = (v: unknown): v is string => identity(v) && v.startsWith('human:');
const turnRef = (v: unknown): v is string => typeof v === 'string' && v !== '' && chars(v) <= 256 && !SPACE.test(v);
const codes = (v: unknown, rule: RegExp): v is string[] =>
  Array.isArray(v) && v.length >= 1 && v.length <= 32 && v.every((c) => matches(c, rule)) && new Set(v).size === v.length;

/** An added field is a short scalar under a name that does not say it holds content. */
const extrasFit = (record: Obj, known: string[]) => Object.entries(record).every(([key, v]) => {
  if (known.includes(key)) return true;
  const name = key.normalize('NFKC').toLowerCase().replace(/ß/g, 'ss').replace(/[^\p{L}\p{N}]/gu, '');
  return !PAYLOAD_KEY.test(name)
    && (v === null || typeof v === 'boolean' || typeof v === 'number' || (typeof v === 'string' && chars(v) <= 512));
});

// Upper then lower case folds as Python's `casefold` does for the letters that matter here.
const partyKey = (ref: string) => ref.normalize('NFKC').toUpperCase().toLowerCase();
const fingerprint = (ref: string) => FINGERPRINT.exec(partyKey(ref))?.[1] ?? null;

/** One key under two spellings is one party. */
function sameParty(a: string, b: string): boolean {
  if (partyKey(a) === partyKey(b)) return true;
  const x = fingerprint(a);
  const y = fingerprint(b);
  return x !== null && y !== null && (x.startsWith(y) || y.startsWith(x));
}

const party = (v: unknown): v is string =>
  identity(v) && /^(?:human|agent):/.test(v) && (partyKey(v).split(':')[1] !== 'fp' || fingerprint(v) !== null);

const named = (v: unknown) => typeof v === 'string' && /[^\s\x1c-\x1f\x85]/.test(v);
const turnFits = (t: unknown) =>
  isObj(t) && named(t.turn_id) && (absent(t.parent_turn_id) || named(t.parent_turn_id))
  && ['human', 'agent', 'system'].includes(t.role as string) && identity(t.author) && t.author.startsWith(`${t.role as string}:`)
  && matches(t.content_digest, DIGEST) && when(t.at) !== null;

/** Whether `facets.conversation` loads as a thread; `hitl context show` and `handoff list` need it to. */
function threadLoads(block: Obj): boolean {
  const { schema_version: version, session_ref: session, turns = [] } = block;
  return (version === undefined || typeof version === 'string')
    && (absent(session) || matches(session, DIGEST))
    && Array.isArray(turns) && turns.every(turnFits);
}

// ── What is shown ────────────────────────────────────────────────────────

export interface Consent {
  index: number; id: string; subject: string; purpose: string; actions: string[]; givenAt: string;
  expiry: string | null; withdrawable: boolean; withdrawnAt: string | null; turn: string | null; digest: string;
}
export interface ShownItem { kind: string; digest: string; renderedAt: string }
export interface Decision {
  index: number; turn: string;
  /** The turn as `--turn` takes it, to match the filter with. Never printed: `turn` is. */
  turnRef: string;
  decision: string; reason: string; decidedBy: string; decidedAt: string | null;
  items: ShownItem[]; itemCount: number; root: string; approval: string | null;
}
export interface Handoff {
  index: number; turn: string; from: string; to: string; at: string; scope: string[]; reason: string;
  signature: string; signer: string | null; signerKey: string | null; runId: string | null;
}

export type ConversationView =
  | { kind: 'absent' }
  | { kind: 'malformed' }
  | {
      kind: 'ok';
      /** Entries of the three lists, readable or not. */
      total: number;
      /** `false`: the thread does not load, so no decision and no handoff is shown. */
      threadFits: boolean;
      consents: Held<Records<Consent>>;
      decisions: Held<Records<Decision>>;
      handoffs: Held<Records<Handoff>>;
    };

function consent(r: Obj, index: number): Consent | null {
  const {
    consent_id: id, subject_ref: subject, purpose, action, given_at: given, expiry, withdrawable,
    withdrawn_at: withdrawn, turn_ref: turn, receipt_digest: receipt,
  } = r;
  if (
    !extrasFit(r, CONSENT_FIELDS) || !matches(id, CONSENT_ID) || !human(subject) || !matches(purpose, CONCEPT)
    || !codes(action, CONCEPT) || !timestamp(given) || typeof withdrawable !== 'boolean' || !matches(receipt, DIGEST)
    || !(absent(expiry) || (timestamp(expiry) && when(expiry)! > when(given)!))
    || !(absent(withdrawn) || (withdrawable && timestamp(withdrawn) && when(withdrawn)! >= when(given)!))
    || !(absent(turn) || turnRef(turn))
  ) return null;
  return {
    index, id, subject: shownRef(subject), purpose: clip(purpose), actions: action.map(clip), givenAt: given,
    expiry: expiry ?? null, withdrawable, withdrawnAt: withdrawn ?? null, turn: absent(turn) ? null : shownRef(turn), digest: receipt,
  };
}

const shownFits = (i: unknown): i is Obj =>
  isObj(i) && Object.keys(i).every((k) => ITEM_FIELDS.includes(k)) && matches(i.item_kind, CODE)
  && i.item_kind.length <= 64 && matches(i.item_digest, DIGEST) && timestamp(i.rendered_at);

function decision(r: Obj, index: number): Decision | null {
  const {
    turn_ref: turn, shown_context: items, decision: made, reason, decided_by: by, context_root: root,
    decided_at: at, nf086_approval_ref: approval,
  } = r;
  // A digest is also a code by its shape, so one rule covers both forms of a reason.
  if (
    !extrasFit(r, DECISION_FIELDS) || !turnRef(turn) || !matches(made, CODE) || !matches(reason, CODE) || !human(by)
    || !matches(root, DIGEST) || !(absent(at) || timestamp(at)) || !(absent(approval) || matches(approval, DIGEST))
    || !Array.isArray(items) || items.length < 1 || items.length > 1024 || !items.every(shownFits)
  ) return null;
  return {
    index, turn: shownRef(turn), turnRef: turn, decision: made, reason, decidedBy: shownRef(by), decidedAt: at ?? null, root, approval: approval ?? null,
    itemCount: items.length,
    items: items.slice(0, SHOWN_LIMIT).map((i) => ({
      kind: i.item_kind as string, digest: i.item_digest as string, renderedAt: i.rendered_at as string,
    })),
  };
}

function handoff(r: Obj, index: number): Handoff | null {
  const { turn_ref: turn, from_party: from, to_party: to, at, scope, reason, sig, signer, signer_key: key, run_id: run } = r;
  if (
    !extrasFit(r, HANDOFF_FIELDS) || !turnRef(turn) || !party(from) || !party(to) || sameParty(from, to)
    || !timestamp(at) || !codes(scope, CODE) || !matches(reason, CODE) || !matches(sig, SIGNATURE)
    || !(absent(signer) || party(signer)) || !(absent(key) || matches(key, SIGNER_KEY))
    || !(absent(run) || matches(run, RUN_ID))
  ) return null;
  // An ed25519 signature names its signer, one of the two parties, and the key; a digest names no key.
  if (
    sig.startsWith('ed25519:')
      ? absent(signer) || absent(key) || !(sameParty(signer, from) || sameParty(signer, to))
      : !absent(key)
  ) return null;
  return {
    index, turn: shownRef(turn), from: shownRef(from), to: shownRef(to), at, scope: scope.map(clip), reason,
    signature: sig, signer: absent(signer) ? null : shownRef(signer), signerKey: key ?? null, runId: run ?? null,
  };
}

/** One stored list; an entry that its model refuses is named by its position only. */
function records<T>(raw: unknown, parse: (r: Obj, index: number) => T | null): Records<T> | 'unfit' {
  if (!Array.isArray(raw)) return 'unfit';
  const list = readList<T>(
    raw.slice(0, MAX_RECORDS),
    (r, index) => {
      const row = parse(r, index);
      return row && { row, at: 0 };
    },
    () => null,
    () => false,
  );
  if (raw.length <= MAX_RECORDS) return list;
  const over = 'The run records more than 10,000 entries in this list; the rest are not read.';
  return { ...list, total: raw.length, defects: [over, ...list.defects] };
}

export function readConversation(detail: { manifest?: Record<string, unknown> }): ConversationView {
  const facets = isObj(detail.manifest) && isObj(detail.manifest.facets) ? detail.manifest.facets : {};
  const block = facets.conversation;
  if (block === undefined || block === null) return { kind: 'absent' };
  if (!isObj(block)) return { kind: 'malformed' };
  const threadFits = threadLoads(block);
  // A key that is there with no list under it is a defect to the commands, not an absent list.
  const list = <T,>(key: string, parse: (r: Obj, index: number) => T | null) =>
    (block[key] === undefined ? null : records(block[key], parse));
  const consents = list('consent', consent);
  const decisions = list('decision_context', decision);
  const handoffs = list('handoff', handoff);
  return {
    kind: 'ok',
    total: size(consents) + size(decisions) + size(handoffs),
    threadFits,
    consents,
    decisions: threadFits ? decisions : null,
    handoffs: threadFits ? handoffs : null,
  };
}
