/**
 * "Records of a run" on the Evidence tab, which has no tab id of its own: `?records=<kind>`
 * names its kind, and the command palette opens it there.
 */
export const RECORDS_PARAM = 'records';
export const RECORDS_ASKED = 'novafabric:recordsasked';

/** Set by the palette and taken once by the panel, which may only be drawn afterwards. */
let asked = false;

export function askForRecords(): void {
  asked = true;
  window.dispatchEvent(new Event(RECORDS_ASKED));
}

export function takeRecordsRequest(): boolean {
  const was = asked;
  asked = false;
  return was;
}
