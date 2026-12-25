/**
 * The lab experiment and the instruments a run declared, as `facets.science_provenance` of its
 * manifest holds them (ADR-0164).
 *
 * Shows what `nova science lab show` and `nova science instrument show` print
 * (`src/novafabric/cli/science.py`). Stored values only: no digest is computed again, no
 * instrument reference is matched and no time is compared.
 *
 * The rules below mirror the models in `src/novafabric/science/lab.py`: a record they would
 * refuse is never printed, and only the declared fields are ever read out. The commands also
 * run the secret scanner of the capture over every text; here only common key shapes are
 * looked for.
 */
import { held, instant, readList, size, type Held } from './embodied';
import type { Records } from './frontierSafety';
import { clip, isObj } from './mediaProvenance';
import { holdsSecret } from './shownText';

const LAB_KINDS = ['self_driving', 'cloud_lab', 'manual', 'simulation'];
const SIM_TO_REAL = ['sim', 'real', 'hybrid'];
const MAX_ITEMS = 256;
const MAX_VALUES = 4096;
const MAX_DEPTH = 8;

// ── What a block may not hold (`check_no_payload`) ───────────────────────

const DIGEST = /^sha256:[0-9a-f]{64}$/;
const SECRET_KEY = /secret|password|passwd|token|apikey|credential|privatekey|bearer|cookie/;
const PAYLOAD_KEY = /telemetry|rawdata|rawbytes|payload|reading|measurement|timeseries|waveform|spectrum|spectra|sensordata|datastream|sample|dataset|blob|frames|image|pixels/;

/** The length the model counts: characters, not UTF-16 units. */
const chars = (text: string) => Array.from(text).length;

/** Whether the block holds telemetry, raw data or a credential, or is too large to tell. */
function refused(root: unknown): boolean {
  let seen = 0;
  const bad = (value: unknown, depth: number): boolean => {
    seen += 1;
    if (seen > MAX_VALUES || depth > MAX_DEPTH) return true;
    if (typeof value === 'string') {
      return chars(value) > MAX_ITEMS || holdsSecret(value);
    }
    if (Array.isArray(value)) return value.length > MAX_ITEMS || value.some((v) => bad(v, depth + 1));
    if (!isObj(value)) return false;
    return Object.entries(value).some(([key, v]) => {
      const name = key.normalize('NFKC').toLowerCase().replace(/[^\p{L}\p{N}]/gu, '');
      // A digest or a count under such a name points at the data; it does not hold it.
      const reference = (name.endsWith('digest') && typeof v === 'string' && DIGEST.test(v))
        || (name.endsWith('count') && Number.isInteger(v) && (v as number) >= 0);
      return chars(key) > MAX_ITEMS || SECRET_KEY.test(name) || (PAYLOAD_KEY.test(name) && !reference) || bad(v, depth + 1);
    });
  };
  return bad(root, 0);
}

// ── Field rules ──────────────────────────────────────────────────────────

const digest = (v: unknown): v is string => typeof v === 'string' && DIGEST.test(v);
const optionalDigest = (v: unknown) => v === undefined || v === null || digest(v);
const identifier = (v: unknown): v is string =>
  typeof v === 'string' && v.trim() !== '' && chars(v) <= MAX_ITEMS && !/[\x00-\x1f\x7f]/.test(v);
const version = (v: unknown) => v === undefined || identifier(v);
const timestamp = (v: unknown): v is string => typeof v === 'string' && chars(v) <= 64 && instant(v) !== null;

// ── What is shown ────────────────────────────────────────────────────────

export interface Experiment {
  kind: string; simToReal: string; labRun: string; protocol: string; outcome: string;
  startedAt: string | null; node: string | null; instrumentRefs: number; digest: string;
}
export interface Instrument {
  id: string; type: string; firmware: string; calibration: string; calibratedAt: string;
  manufacturer: string; digest: string;
}

export type ScienceView =
  | { kind: 'absent' }
  | { kind: 'malformed' }
  | {
      kind: 'ok';
      /** The lab experiment and the instrument records together. */
      total: number;
      experiment: Held<Experiment>;
      instruments: Held<Records<Instrument>>;
    };

function readExperiment(raw: unknown): Experiment | 'unfit' {
  if (!isObj(raw) || refused(raw)) return 'unfit';
  const refs = raw.instrument_refs ?? [];
  const started = raw.started_at ?? null;
  if (
    !version(raw.schema_version) || !LAB_KINDS.includes(raw.lab_kind as string)
    || !SIM_TO_REAL.includes(raw.sim_to_real as string) || !identifier(raw.run_id)
    || !digest(raw.protocol_ref) || !digest(raw.outcome_digest) || !digest(raw.experiment_digest)
    || !optionalDigest(raw.node_ref) || !optionalDigest(raw.capsule_root)
    || (started !== null && !timestamp(started))
    || !Array.isArray(refs) || !refs.every(digest) || new Set(refs).size < refs.length
  ) return 'unfit';
  return {
    kind: raw.lab_kind as string,
    simToReal: raw.sim_to_real as string,
    labRun: clip(raw.run_id),
    protocol: raw.protocol_ref,
    outcome: raw.outcome_digest,
    startedAt: started as string | null,
    node: (raw.node_ref ?? null) as string | null,
    instrumentRefs: refs.length,
    digest: raw.experiment_digest,
  };
}

const readInstruments = (raw: unknown): Records<Instrument> | 'unfit' => (!Array.isArray(raw) ? 'unfit' : readList<Instrument>(
  raw,
  (r) => {
    const { instrument_id: id, instrument_class: type, manufacturer_ref: maker } = r;
    const { firmware_digest: firmware, calibration_ref: calibration, record_digest: record } = r;
    if (
      !version(r.schema_version) || !identifier(id) || !identifier(type) || !identifier(maker)
      || !digest(firmware) || !digest(calibration) || !digest(record) || !timestamp(r.calibration_timestamp)
    ) return null;
    return {
      at: 0,
      row: {
        id: clip(id), type: clip(type), firmware, calibration, calibratedAt: r.calibration_timestamp,
        manufacturer: clip(maker), digest: record,
      },
    };
  },
  (rows) => {
    if (raw.length > MAX_ITEMS) return 'The run records more instruments than a capsule may hold, so none is shown.';
    return new Set(rows.map((p) => p.row.digest)).size < rows.length
      ? 'Two instrument records share one record digest, so none is shown.' : null;
  },
  refused,
));

export function readScience(detail: { manifest?: Record<string, unknown> }): ScienceView {
  const facets = isObj(detail.manifest) && isObj(detail.manifest.facets) ? detail.manifest.facets : {};
  const block = facets.science_provenance;
  if (block === undefined || block === null) return { kind: 'absent' };
  if (!isObj(block)) return { kind: 'malformed' };
  const experiment = held(block.lab_experiment, readExperiment);
  const instruments = held(block.instrument_provenance, readInstruments);
  return { kind: 'ok', total: (experiment === null ? 0 : 1) + size(instruments), experiment, instruments };
}
