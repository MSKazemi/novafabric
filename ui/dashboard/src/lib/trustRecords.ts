/**
 * Three records a run stored about its model, the organisations behind its evidence and the
 * parties attributed a part in it: `facets.model_provenance`, `facets.federation.trust_path` and
 * `facets.risk_transfer.liability_chain` of its manifest.
 *
 * Shows what `nova model chain show`, `nova trust-path show` and `nova insurance liability show`
 * print. Stored values only: no chain is walked, no head is computed, no signature is checked and
 * nothing is attributed.
 *
 * The rules below mirror `provenance/model_provenance.py`, `federation/trust_path.py` and
 * `risk_transfer/liability.py`. Each command prints its record whole or not at all, and so does
 * the page: one value the model would refuse, and nothing of that record is read out.
 */
import type { Held } from './embodied';
import { isObj } from './mediaProvenance';
import { shownText } from './shownText';

type Obj = Record<string, unknown>;

export const STAGES = ['base', 'continued_pretrain', 'sft', 'rlhf', 'dpo', 'distilled', 'merged'];
const SCHEMES = ['model_signing_manifest', 'representation_declared', 'merkle_tree'];
const STATUSES = ['match', 'mismatch', 'unpinned'];
const FLAGS = ['refs_resolvable', 'signature_ok', 'sealed_into_root', 'chain_walk_ok', 'acyclic', 'no_broken_parent', 'fingerprint_pinned'];
const HOP_FIELDS = ['from_org', 'to_org', 'statement_digest', 'anchor_digest', 'signature', 'subject_public_key', 'max_path_length'];
export const ROLES = ['principal', 'deployer', 'operator', 'vendor', 'model_provider', 'integrator', 'agent', 'third_party'];
const MARKERS = ['recorded', 'disputed', 'none'];
// A key that reads as a finding: the model refuses it anywhere in an entry.
const DETERMINATION = /fault|verdict|liable|culpab|negligen|blame|guilt|responsib|apportion|adjudic|determination|ruling|judgment|judgement|liabilityshare|liabilitypercent|liabilityassign|liabilityfinding|payout|payable|indemn|settlementamount|settledamount|remedy|remedies|damages|servicecredit|penalt|compensat|reimburs|claimdecision|claimstatus|claimapproved|claimdenied|approv|denied|denial|iscovered|coverageapplies|coveragedecision|coveragegranted|coverageconfirmed|policyresponds|premium|underwrit|riskscore|riskrating/;

const DIGEST = /^sha256:[0-9a-f]{64}$/;
const URI = /^[a-z][a-z0-9+.-]*:\/\/[^\s\x1c-\x1f\x85]+$/;
const ORG = /^[\x21-\x7e]{1,256}$/;
const BASE64 = /^[A-Za-z0-9+/]+={0,2}$/;

// ── Field rules ──────────────────────────────────────────────────────────

/** The length the models count: characters, not UTF-16 units. */
const chars = (text: string) => Array.from(text).length;
const digest = (v: unknown): v is string => typeof v === 'string' && DIGEST.test(v);
const ref = (v: unknown) => typeof v === 'string' && chars(v) <= 2048 && (DIGEST.test(v) || URI.test(v));
const str = (v: unknown): v is string => typeof v === 'string';
const sized = (v: unknown, max: number) => str(v) && v !== '' && chars(v) <= max;
const filled = (v: unknown): v is string => str(v) && /[^\s\x1c-\x1f\x85]/.test(v);
/** A missing value or `null`, or one that fits. */
const opt = (v: unknown, rule: (v: unknown) => boolean) => v === undefined || v === null || rule(v);
const flag = (v: unknown) =>
  v === true || v === false || v === 0 || v === 1 || (str(v) && /^(?:true|false|t|f|yes|no|y|n|on|off|0|1)$/i.test(v));
const oneOf = (v: unknown, values: string[]) => values.includes(v as string);
const model = (v: unknown, rule: (o: Obj) => boolean) => isObj(v) && rule(v);
const listOf = (v: unknown, rule: (o: Obj) => boolean) => Array.isArray(v) && v.every((entry) => model(entry, rule));

/** Text as the command prints it: what is not printable is written as its code. */
const printable = (text: string) =>
  shownText(text).replace(/(?! )[\p{C}\p{Z}]/gu, (c) => `\\u${c.codePointAt(0)!.toString(16).padStart(4, '0')}`);

// ── The model-provenance facet ───────────────────────────────────────────

const card = (c: Obj) =>
  digest(c.card_digest) && filled(c.dataset_version) && (c.unbound === undefined || flag(c.unbound));

const checkpoint = (h: Obj) =>
  oneOf(h.stage, STAGES) && filled(h.checkpoint_id) && chars(h.checkpoint_id) <= 2048 && digest(h.checkpoint_digest)
  && opt(h.parent, (p) => (Array.isArray(p) ? p.every(digest) : digest(p))) && opt(h.attestation_ref, ref);

const registered = (r: Obj) =>
  str(r.registry) && sized(r.name, 256) && sized(r.version, 64) && str(r.resolved_at)
  && [r.alias, r.registry_source, r.registry_workspace, r.version_created_at, r.source_run_id, r.logged_model_id, r.registry_status]
    .every((v) => opt(v, str))
  && (r.basis === undefined || r.basis === 'declared_by_caller');

/** The whole facet is read before a hop is shown: the command refuses all of it for one value. */
const facetFits = (f: Obj) =>
  (f.schema_version === undefined || str(f.schema_version)) && str(f.model_id)
  && opt(f.model_signing_ref, ref) && opt(f.slsa_provenance_ref, ref)
  && (f.data_card_refs === undefined || listOf(f.data_card_refs, card))
  && opt(f.checkpoint_chain, (v) => listOf(v, checkpoint))
  && opt(f.checkpoint_chain_head, digest) && opt(f.bound_root, digest)
  && opt(f.weight_fingerprint, (v) => model(v, (p) =>
    oneOf(p.fingerprint_scheme, SCHEMES) && digest(p.fingerprint_digest) && opt(p.bound_root, digest)))
  && opt(f.fingerprint_check, (v) => model(v, (c) =>
    oneOf(c.status, STATUSES) && opt(c.pinned_digest, str) && opt(c.observed_digest, str)))
  && opt(f.verified, (v) => model(v, (flags) => FLAGS.every((name) => opt(flags[name], flag))))
  && opt(f.registered_models, (v) => listOf(v, registered));

export interface Checkpoint { stage: string; id: string; digest: string; parents: string[] }
export interface ModelChain { id: string; hops: Checkpoint[] }

function readModel(block: Obj): ModelChain | 'unfit' {
  if (!facetFits(block)) return 'unfit';
  return {
    id: printable(block.model_id as string),
    hops: ((block.checkpoint_chain ?? []) as Obj[]).map((h) => ({
      stage: h.stage as string,
      id: printable(h.checkpoint_id as string),
      digest: h.checkpoint_digest as string,
      parents: [h.parent ?? []].flat() as string[],
    })),
  };
}

// ── The trust path ───────────────────────────────────────────────────────

const base64 = (v: unknown, cap: number) => str(v) && v.length <= cap && v.length % 4 === 0 && BASE64.test(v);

/** The depth constraint as the model reads it: a whole number from 0 to 16, or `null`. */
function depth(v: unknown): number | null | 'unfit' {
  if (v === undefined || v === null) return null;
  const n = typeof v === 'boolean' || (str(v) && /^\s*\+?\d+(?:\.0*)?\s*$/.test(v)) ? Number(v) : v;
  return typeof n === 'number' && Number.isInteger(n) && n >= 0 && n <= 16 ? n : 'unfit';
}

// An unknown field on a hop is unsigned material: the model refuses the path.
const hopFits = (h: Obj) =>
  Object.keys(h).every((key) => HOP_FIELDS.includes(key))
  && [h.from_org, h.to_org].every((org) => str(org) && ORG.test(org))
  && digest(h.statement_digest) && digest(h.anchor_digest) && base64(h.signature, 128)
  && base64(h.subject_public_key, 256) && !(h.subject_public_key as string).includes('PRIVATE')
  && depth(h.max_path_length) !== 'unfit';

export interface TrustHop { from: string; to: string; statement: string; anchor: string; maxLength: number | null }

function readPath(raw: unknown): TrustHop[] | 'unfit' {
  const hops = isObj(raw) ? raw.hops : raw;
  if (!Array.isArray(hops) || hops.length < 1 || hops.length > 16 || !listOf(hops, hopFits)) return 'unfit';
  return (hops as Obj[]).map((h) => ({
    from: shownText(h.from_org as string),
    to: shownText(h.to_org as string),
    statement: h.statement_digest as string,
    anchor: h.anchor_digest as string,
    maxLength: depth(h.max_path_length) as number | null,
  }));
}

// ── The liability chain ──────────────────────────────────────────────────

/** Whether a value holds a finding-shaped key, or is larger than the model takes. */
function determination(v: unknown, deep = 0): boolean {
  if (deep > 12) return true;
  if (str(v)) return chars(v) > 256;
  if (Array.isArray(v)) return v.length > 256 || v.some((x) => determination(x, deep + 1));
  return isObj(v) && Object.entries(v).some(([key, x]) =>
    chars(key) > 256 || DETERMINATION.test(key.toLowerCase().replace(/[^a-z0-9]/g, '')) || determination(x, deep + 1));
}

export interface Attribution {
  role: string; party: string; actedAs: string | null; basis: string | null; marker: string;
}

function attribution(e: Obj): boolean {
  const marker = e.contribution_marker === undefined ? 'none' : e.contribution_marker;
  return oneOf(e.role, ROLES) && digest(e.party_ref) && opt(e.acted_as_ref, digest) && opt(e.basis_ref, digest)
    && oneOf(marker, MARKERS) && (marker === 'none' || digest(e.basis_ref))
    && e.acted_as_ref !== e.party_ref && !determination(e);
}

/** A repeated role for a party, an "acted as" that names no party here, or a circle of them. */
function chainBroken(edges: Attribution[]): boolean {
  const parties = new Set(edges.map((e) => e.party));
  if (new Set(edges.map((e) => `${e.role} ${e.party}`)).size < edges.length) return true;
  let open = edges.filter((e) => e.actedAs !== null);
  if (open.some((e) => !parties.has(e.actedAs!))) return true;
  for (;;) {
    const from = new Set(open.map((e) => e.party));
    const next = open.filter((e) => from.has(e.actedAs!));
    if (next.length === open.length) return open.length > 0;
    open = next;
  }
}

function readLiability(raw: unknown): Attribution[] | 'unfit' | null {
  if (raw === undefined || raw === null) return null;
  if (!Array.isArray(raw) || raw.length > 64 || !listOf(raw, attribution)) return 'unfit';
  const edges = (raw as Obj[]).map((e) => ({
    role: e.role as string,
    party: e.party_ref as string,
    actedAs: (e.acted_as_ref ?? null) as string | null,
    basis: (e.basis_ref ?? null) as string | null,
    marker: (e.contribution_marker ?? 'none') as string,
  }));
  if (chainBroken(edges)) return 'unfit';
  // An empty list is "not recorded" to the command.
  return edges.length ? edges : null;
}

// ── The three records ────────────────────────────────────────────────────

export interface TrustView {
  /** Hops and entries; a record with none, or one that cannot be read, counts as one. */
  total: number;
  model: Held<ModelChain>;
  trustPath: Held<TrustHop[]>;
  liability: Held<Attribution[]>;
}

const entries = (v: unknown[] | 'unfit' | null) => (v === null ? 0 : v === 'unfit' ? 1 : v.length);

export function readTrustRecords(detail: { manifest?: Record<string, unknown> }): TrustView {
  const facets = isObj(detail.manifest) && isObj(detail.manifest.facets) ? detail.manifest.facets : {};
  const { model_provenance: provenance, federation, risk_transfer: risk } = facets;
  // A block that is no mapping is "not recorded" to the first two commands, not to the third.
  const chain = isObj(provenance) ? readModel(provenance) : null;
  const trustPath = isObj(federation) && Object.hasOwn(federation, 'trust_path') ? readPath(federation.trust_path) : null;
  const liability = isObj(risk) ? readLiability(risk.liability_chain) : risk === undefined || risk === null ? null : 'unfit';
  const hops = chain === null ? 0 : chain === 'unfit' ? 1 : chain.hops.length || 1;
  return { total: hops + entries(trustPath) + entries(liability), model: chain, trustPath, liability };
}
