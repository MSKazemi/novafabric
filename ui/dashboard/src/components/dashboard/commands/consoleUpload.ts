/**
 * Running a check of files you hold on the server (experimental).
 *
 * The routes are those of the console reads, `POST /api/console/read/<slug>`. A file is
 * sent as the base64 of its bytes, a public key as its text; no path leaves the browser.
 * The server checks the same caps: they are repeated here so that a file over one, or one
 * that holds the text `PRIVATE KEY`, is not sent at all. Other key formats are not detected.
 * A Python guard keeps `consoleUploadOperations.json` equal to the server's registry.
 */
import type { CommandDef } from './commandRegistry';
import { readParams, type ReadOperationEntry } from './consoleRead';
import operations from './consoleUploadOperations.json';

export interface UploadOperationEntry extends ReadOperationEntry {
  /** Parameter that holds the bytes of a file -> the form field that chooses it. */
  files: Readonly<Record<string, string>>;
  /** Parameter that holds the text of a file (a public key) -> its form field. */
  texts?: Readonly<Record<string, string>>;
  /** Parameters that are lists on the server: the one value of the form is sent in one. */
  lists?: readonly string[];
  /** Parameters besides the files without which the server refuses the request. */
  required?: readonly string[];
  /** Fields of the command line that the result does not depend on: never sent. */
  notSent?: readonly string[];
  /** Parameter that holds a file -> the most bytes of it. */
  maxBytes: Readonly<Record<string, number>>;
  /** The most bytes of all files together. */
  totalBytes?: number;
}

export const UPLOAD_OPERATIONS: Readonly<Record<string, UploadOperationEntry>> = operations;

/** A file the user chose; `pick` tells one choice from the next, of the same name too. */
export interface ChosenFile {
  file: File;
  pick: number;
}

/** Form field -> the file chosen for it. */
export type ChosenFiles = Readonly<Record<string, ChosenFile>>;

/** The form fields that take a file, each with its parameter. */
export function fileFields(operation: UploadOperationEntry): Record<string, string> {
  return Object.fromEntries(
    Object.entries({ ...operation.files, ...operation.texts }).map(([param, key]) => [key, param]),
  );
}

const labelOf = (cmd: CommandDef, key: string): string =>
  cmd.fields.find((field) => field.key === key)?.label ?? key;

/** Why Run is off, one phrase for each reason; empty when the request can be made. */
export function uploadNeeds(
  cmd: CommandDef,
  values: Record<string, string>,
  operation: UploadOperationEntry,
  chosen: ChosenFiles,
): string[] {
  const needs: string[] = [];
  const required = new Set(operation.required ?? []);
  let total = 0;
  for (const [key, param] of Object.entries(fileFields(operation))) {
    const label = labelOf(cmd, key);
    const picked = chosen[key];
    if (!picked) {
      if (param in operation.files || required.has(param)) needs.push(`choose a file for ${label}`);
      // The command line would name a file that Run does not send.
      else if ((values[key] ?? '').trim() !== '') needs.push(`choose the file of ${label}, or clear it`);
      continue;
    }
    if (param in operation.files) total += picked.file.size;
    const cap = operation.maxBytes[param]!;
    if (picked.file.size > cap) {
      needs.push(`${label} is over ${cap} bytes; the command in a terminal reads it`);
    }
  }
  if (operation.totalBytes !== undefined && total > operation.totalBytes) {
    needs.push(`the files are together over ${operation.totalBytes} bytes`);
  }
  for (const [param, key] of Object.entries(operation.params)) {
    if (required.has(param) && (values[key] ?? '').trim() === '') needs.push(`give ${labelOf(cmd, key)}`);
  }
  return needs;
}

/** The parameters that are not files. */
export function plainParams(
  cmd: CommandDef,
  values: Record<string, string>,
  operation: UploadOperationEntry,
): Record<string, unknown> {
  const params: Record<string, unknown> = readParams(cmd, values, operation.params);
  for (const name of operation.lists ?? []) {
    // A repeatable field gives a list already.
    if (name in params && !Array.isArray(params[name])) params[name] = [params[name]];
  }
  return params;
}

function bytesOf(file: File): Promise<Uint8Array> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(new Uint8Array(reader.result as ArrayBuffer));
    reader.onerror = () => reject(reader.error);
    reader.readAsArrayBuffer(file);
  });
}

/** `String.fromCharCode` takes its bytes as arguments, so it is given them in parts. */
const PART = 0x8000;

function base64(bytes: Uint8Array): string {
  let text = '';
  for (let at = 0; at < bytes.length; at += PART) {
    text += String.fromCharCode(...bytes.subarray(at, at + PART));
  }
  return btoa(text);
}

export type BuiltUpload = { params: Record<string, unknown> } | { notSent: string };

/** The body of the request, or why nothing is sent. The chosen files are read here. */
export async function uploadParams(
  cmd: CommandDef,
  values: Record<string, string>,
  operation: UploadOperationEntry,
  chosen: ChosenFiles,
): Promise<BuiltUpload> {
  const params = plainParams(cmd, values, operation);
  for (const [key, param] of Object.entries(fileFields(operation))) {
    const picked = chosen[key];
    if (!picked) continue;
    let bytes: Uint8Array;
    try {
      bytes = await bytesOf(picked.file);
    } catch {
      return { notSent: `${labelOf(cmd, key)} could not be read, so nothing was sent.` };
    }
    // Byte for byte, so that the words are found in a file of any encoding.
    if (new TextDecoder('latin1').decode(bytes).includes('PRIVATE KEY')) {
      return { notSent: `${labelOf(cmd, key)} holds a private key, so nothing was sent.` };
    }
    params[param] = param in operation.files ? base64(bytes) : new TextDecoder().decode(bytes);
  }
  return { params };
}
