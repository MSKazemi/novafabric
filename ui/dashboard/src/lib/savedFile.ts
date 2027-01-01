/**
 * File names for the commands beside the forms that take pasted text. The CLI reads a
 * file, so the line names one after what the text calls itself, and its note says to
 * save the text there first. Only a plain name is taken from the text.
 */
const PLAIN_NAME = /^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/;

/** `<name>.yaml` from an asset spec's top-level `name:`, else `spec.yaml`. */
export function specFile(yaml: string): string {
  const name = /^name:[ \t]*(["']?)([^"'\r\n#]*?)\1[ \t\r]*(?:#.*)?$/m.exec(yaml)?.[2] ?? '';
  return PLAIN_NAME.test(name) ? `${name}.yaml` : 'spec.yaml';
}

/** `<report_id>.json` from an audit report, else `audit-report.json`. */
export function auditReportFile(json: string): string {
  try {
    const id = (JSON.parse(json) as { report_id?: unknown } | null)?.report_id;
    if (typeof id === 'string' && PLAIN_NAME.test(id)) return `${id}.json`;
  } catch {
    // Not JSON yet: the form is still being filled.
  }
  return 'audit-report.json';
}

/** The note that goes with such a line. */
export const saveNote = (what: string, file: string) => `save ${what} as ${file} first`;
