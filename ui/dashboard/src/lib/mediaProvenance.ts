/**
 * The media provenance a run recorded, as `facets.media_provenance` and
 * `facets.watermark_presence` of its manifest hold them.
 *
 * Shows what `nova provenance show`, `nova provenance output` and
 * `nova provenance watermark show` print (`src/novafabric/cli/provenance.py`). Everything
 * here is a stored result: nothing is compared again. An entry that does not fit the record
 * shape is named by its index only and never printed; the CLI answers a block with such an
 * entry as if the run had none.
 */

/** Rows kept per list, so a run with many media parts does not build an unbounded table. */
export const ROW_LIMIT = 200;

/** Longest text shown from the record; the rest is cut and marked. */
const TEXT_LIMIT = 200;

export interface BoundManifest {
  content: string;
  direction: 'input' | 'output';
  kind: string;
  manifest: string;
  signer: string | null;
  activeOk: boolean;
  /** `null`: the manifest declares no hash binding. A missing claim, not a failed one. */
  bindingOk: boolean | null;
  /** `null`: not checked. No offline certificate chain verifier ships. */
  certChainOk: boolean | null;
  certChainReason: string | null;
  boundAgainst: 'blob_bytes' | 'recorded_hash';
  bytesCaptured: boolean;
  producingModel: string | null;
  producingRunId: string | null;
  /** `null`: no claim either way. */
  markingClaimed: boolean | null;
  receipt: string | null;
}

export interface WatermarkClaim {
  content: string;
  method: string;
  /** `null`: no claim exists. Never the same as `false`. */
  present: boolean | null;
  source: string;
}

export interface RecordedList<T> {
  schemaVersion: string;
  partsScanned: number;
  /** The first `ROW_LIMIT` entries that fit the record shape. */
  rows: T[];
  /** Entries in the record, shown or not. */
  total: number;
  /** One line per entry that does not fit the record shape. */
  defects: string[];
}

export interface BindingCounts {
  total: number;
  matched: number;
  failed: number;
  undeclared: number;
}

export type ManifestBlock =
  | { kind: 'absent' }
  | { kind: 'malformed' }
  | ({ kind: 'ok'; manifestsFound: number; refused: string[]; counts: BindingCounts; outputs: BoundManifest[]; outputTotal: number }
    & RecordedList<BoundManifest>);

export type WatermarkBlock =
  | { kind: 'absent' }
  | { kind: 'malformed' }
  | ({ kind: 'ok' } & RecordedList<WatermarkClaim>);

export type MediaProvenanceView =
  | { kind: 'unavailable' }
  | { kind: 'read'; manifests: ManifestBlock; watermarks: WatermarkBlock };

type Obj = Record<string, unknown>;

export const isObj = (v: unknown): v is Obj => typeof v === 'object' && v !== null && !Array.isArray(v);
const isText = (v: unknown): v is string => typeof v === 'string' && v.length > 0;
export const clip = (text: string) => (text.length > TEXT_LIMIT ? `${text.slice(0, TEXT_LIMIT)}…` : text);
const textOrNull = (v: unknown) => (isText(v) ? clip(v) : null);
const flagOrNull = (v: unknown) => (typeof v === 'boolean' ? v : null);
const count = (v: unknown) => (typeof v === 'number' && Number.isInteger(v) && v >= 0 ? v : 0);

function manifestOf(raw: unknown): BoundManifest | null {
  if (!isObj(raw) || !isObj(raw.verified)) return null;
  const { bound_content_hash, direction, manifest_kind, manifest_digest, bound_against, verified } = raw;
  if (!isText(bound_content_hash) || !isText(manifest_kind) || !isText(manifest_digest)) return null;
  if (direction !== 'input' && direction !== 'output') return null;
  if (bound_against !== 'blob_bytes' && bound_against !== 'recorded_hash') return null;
  if (typeof verified.active_manifest_ok !== 'boolean') return null;
  return {
    content: clip(bound_content_hash),
    direction,
    kind: clip(manifest_kind),
    manifest: clip(manifest_digest),
    signer: isObj(raw.signer) ? textOrNull(raw.signer.subject) : null,
    activeOk: verified.active_manifest_ok,
    bindingOk: flagOrNull(verified.hard_binding_ok),
    certChainOk: flagOrNull(verified.cert_chain_ok),
    certChainReason: textOrNull(verified.cert_chain_reason),
    boundAgainst: bound_against,
    bytesCaptured: raw.manifest_bytes_captured === true,
    producingModel: textOrNull(raw.producing_model),
    producingRunId: textOrNull(raw.producing_run_id),
    markingClaimed: flagOrNull(raw.art50_marking_claimed),
    receipt: textOrNull(raw.nf094_receipt_digest),
  };
}

function claimOf(raw: unknown): WatermarkClaim | null {
  if (!isObj(raw)) return null;
  const { bound_content_hash, method, source_of_claim } = raw;
  if (!isText(bound_content_hash) || !isText(method) || !isText(source_of_claim)) return null;
  return {
    content: clip(bound_content_hash),
    method: clip(method),
    present: flagOrNull(raw.present),
    source: clip(source_of_claim),
  };
}

/** Every entry is read, so a count is of the whole record; only the rows are capped. */
function readList<T>(block: Obj, parse: (raw: unknown) => T | null): { all: T[] } & RecordedList<T> | null {
  const raw = block.entries ?? [];
  if (!Array.isArray(raw)) return null;
  const all: T[] = [];
  const defects: string[] = [];
  raw.forEach((entry, index) => {
    const parsed = parse(entry);
    if (parsed) all.push(parsed);
    else if (defects.length < ROW_LIMIT) {
      defects.push(`Entry ${index + 1} does not fit the record shape and is not shown.`);
    }
  });
  return {
    all,
    schemaVersion: textOrNull(block.schema_version) ?? 'unknown',
    partsScanned: count(block.media_parts_scanned),
    rows: all.slice(0, ROW_LIMIT),
    total: raw.length,
    defects,
  };
}

/** A check failed when it was recorded: the manifest did not resolve, or the hashes differ. */
export const bindingFailed = (m: BoundManifest) => !m.activeOk || m.bindingOk === false;

function manifestBlock(facets: Obj): ManifestBlock {
  const block = facets.media_provenance;
  if (block === undefined || block === null) return { kind: 'absent' };
  if (!isObj(block)) return { kind: 'malformed' };
  const list = readList(block, manifestOf);
  if (!list) return { kind: 'malformed' };
  const { all, ...recorded } = list;
  const failed = all.filter(bindingFailed).length;
  const matched = all.filter((m) => m.activeOk && m.bindingOk === true).length;
  const outputs = all.filter((m) => m.direction === 'output');
  const refused = Array.isArray(block.blob_refs_refused)
    ? block.blob_refs_refused.filter(isText).slice(0, ROW_LIMIT).map(clip)
    : [];
  return {
    kind: 'ok',
    ...recorded,
    manifestsFound: count(block.manifests_found),
    refused,
    counts: { total: all.length, matched, failed, undeclared: all.length - matched - failed },
    outputs: outputs.slice(0, ROW_LIMIT),
    outputTotal: outputs.length,
  };
}

function watermarkBlock(facets: Obj): WatermarkBlock {
  const block = facets.watermark_presence;
  if (block === undefined || block === null) return { kind: 'absent' };
  if (!isObj(block)) return { kind: 'malformed' };
  const list = readList(block, claimOf);
  if (!list) return { kind: 'malformed' };
  const { all: _all, ...recorded } = list;
  return { kind: 'ok', ...recorded };
}

export function readMediaProvenance(
  detail: { capsule_available?: boolean; manifest?: Record<string, unknown> },
): MediaProvenanceView {
  if (detail.capsule_available === false) return { kind: 'unavailable' };
  const facets = isObj(detail.manifest) && isObj(detail.manifest.facets) ? detail.manifest.facets : {};
  return { kind: 'read', manifests: manifestBlock(facets), watermarks: watermarkBlock(facets) };
}
