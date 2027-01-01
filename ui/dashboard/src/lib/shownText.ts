/**
 * What a record panel prints in place of a stored text that holds an address or a credential.
 *
 * Only common key shapes are looked for. The capture runs the full secret scanner; this is for a
 * record that was stored without it, or before a rule existed.
 */
import { clip } from './mediaProvenance';

export const HIDDEN_ADDRESS = '(not shown: holds an @, as an e-mail address does)';
export const HIDDEN_SECRET = '(not shown: looks like a credential)';

/** Characters looked at. A panel prints the first 200, and no single rule needs more. */
const SCAN_LIMIT = 2048;

const SECRET_TEXT = /-----begin|private key|bearer |password=|passwd=|secret=|token=|apikey=|api_key=|^data:[^,;]*;base64,|(?:pass(?:word|wd|phrase)|secret(?:[_-]?key)?|(?:api|access)[_ -]?key|token)\s{0,4}[:=]\s{0,4}["']?[^\s"']{8}/i;
const KEY_SHAPE = /(?:nvfk|nvwh)_[\w-]{39}|sk-(?:(?:ant|proj|svcacct|admin)-[\w-]{20}|[A-Za-z0-9]{20})|(?:hf|r8|gsk|ls_|wcs|qdrant)_[A-Za-z0-9]{30}|lsv2_(?:pt|sk|tr)_\w{20}|npm_[A-Za-z0-9]{36}|pypi-AgE[\w-]{50}|dapi[0-9a-f]{32}|SG\.[\w-]{16,}\.[\w-]{32}|GOCSPX-[\w-]{20}|ya29\.[\w-]{30}|hv[sb]\.[\w-]{24}|AGE-SECRET-KEY-1[0-9A-Z]{50}|xai-[A-Za-z0-9]{40}|sk-None-[\w-]{20}|api\.telegram\.org\/(?:file\/)?bot\d{5}|\d{6}:AA[\w-]{30}|(?:hooks\.slack(?:-gov)?\.com\/(?:services|workflows|triggers)|discord(?:app)?\.com\/api(?:\/v\d{1,2})?\/webhooks|webhook\.office\.com\/webhookb2|outlook\.office(?:365)?\.com\/webhook(?:b2)?)\/[\w-]|pplx-[A-Za-z0-9]{40}|tg[po]_v1_[\w-]{40}|[ps]k-lf-[\w-]{30}|gh[pousr]_[A-Za-z0-9]{36}|github_pat_\w{22}|(?:xox[abeoprs]|xapp)-[A-Za-z0-9-]{10}|AIza[\w-]{35}|gl(?:pat|dt|rt|ptt|ft|soat|cbt|imt|oas|agent)-[\w-]{20}|[sr]k_live_[A-Za-z0-9]{16}|pc(?:key|sk)_[\w-]{16}|(?:A3T[A-Z0-9]|AKIA|ASIA|ABIA|ACCA)[A-Z2-7]{16}|eyJ[\w-]{8,}\.eyJ[\w-]{8,}\.|:\/\/(?:[^\s/?#]*:[^\s/?#]*|[\w-]{20,})@|[?&#](?:key|sig|signature|auth|access[_-]?token)=[^&#\s]{8}/;
// A key with no prefix: 32 or 40 letters and digits that are not a hex digest, or 64 hex.
const BARE_KEY = /(?<![A-Za-z0-9])(?![0-9a-f]+(?![A-Za-z0-9]))(?:[A-Za-z0-9]{32}|[A-Za-z0-9]{40})(?![A-Za-z0-9])|(?<![0-9a-f]|sha256:|outputs\/)[0-9a-f]{64}(?![0-9a-f])/;

/** Whether the text has a common key shape, a named secret or a password in a URL. */
export function holdsSecret(text: string): boolean {
  const start = text.slice(0, SCAN_LIMIT);
  return SECRET_TEXT.test(start) || KEY_SHAPE.test(start) || BARE_KEY.test(start);
}

/** Whether an identifier holds an `@`, the full-width and small forms included. */
export const holdsAddress = (text: string) => text.normalize('NFKC').includes('@');

/** An identifier of a person or a turn, as it may be printed. */
export const shownRef = (text: string) => (holdsAddress(text) ? HIDDEN_ADDRESS : clip(text));

/** A free text, or a name that may be a URL, as it may be printed. */
export const shownText = (text: string) => (holdsSecret(text) ? HIDDEN_SECRET : clip(text));
