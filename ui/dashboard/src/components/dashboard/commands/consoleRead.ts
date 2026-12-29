/**
 * Running a read command on the server (experimental).
 *
 * The server has one route for each read operation, `POST /api/console/read/<slug>`,
 * and lists each one in its capabilities. The browser sends typed parameters, never a
 * command line, and never a file path.
 */
import { api, ServeApiError } from '../../../lib/api';
import type { CommandDef } from './commandRegistry';
import { linesOf } from './compactCommands';
import operations from './consoleReadOperations.json';

/**
 * One read operation as the form needs it. `params` names, for each parameter of the
 * server's operation, the form field that holds it. `sameAsCli` is what the form must
 * have set for the CLI to print the same result (its JSON output).
 * A Python guard keeps `slug` and the parameter names equal to the server's registry.
 */
export interface ReadOperationEntry {
  slug: string;
  params: Readonly<Record<string, string>>;
  sameAsCli: Readonly<Record<string, string>>;
  /** Where a value means something else here than in a terminal. */
  note?: string;
}

export const READ_OPERATIONS: Readonly<Record<string, ReadOperationEntry>> = operations;

/** What an operation answers. `result` is what its command prints with `--json`. */
export interface ConsoleReadAnswer {
  operation: string;
  result: unknown;
  /** The server cut the result at its row or size limit. */
  truncated: boolean;
  warnings: string[];
}

export type ReadFailure =
  | 'denied'
  | 'not-found'
  | 'refused'
  | 'too-large'
  | 'busy'
  | 'timed-out'
  | 'unavailable'
  | 'not-sent'
  | 'error';

export type ReadOutcome =
  | { state: 'done'; answer: ConsoleReadAnswer; seconds: number }
  | { state: 'cancelled' }
  | { state: ReadFailure; message: string };

/** For each way a run can fail: what happened, and what the user can do next. */
export const FAILURE_TEXT: Record<ReadFailure, { title: string; next: string }> = {
  denied: {
    title: 'This token may not run this command.',
    next: 'Connect with a token that has the scope the server names, or copy the command and run it in a terminal.',
  },
  'not-found': {
    title: 'The server found nothing with that name.',
    next: 'Check the values in the form and run it again.',
  },
  refused: {
    title: 'The server refused a value.',
    next: 'Correct the field it names and run it again.',
  },
  'too-large': {
    title: 'The result is too large to show here.',
    next: 'Ask for less, or copy the command and run it in a terminal.',
  },
  busy: {
    title: 'The server is busy with other commands.',
    next: 'Wait a moment and run it again.',
  },
  'timed-out': {
    title: 'The command took too long and the server stopped waiting.',
    next: 'Copy the command and run it in a terminal.',
  },
  unavailable: {
    title: 'This server cannot run this command.',
    next: 'Copy it and run it in a terminal.',
  },
  'not-sent': {
    title: 'Nothing was sent.',
    next: 'Choose another file and run it again.',
  },
  error: {
    title: 'The command failed on the server.',
    next: 'Run it again. If it fails again, copy the command and run it in a terminal to see the full error.',
  },
};

/** Where the words above would mislead about a check of files. */
export const UPLOAD_FAILURE_TEXT: Partial<typeof FAILURE_TEXT> = {
  'too-large': {
    title: 'Too large for the server to check.',
    next: 'Copy the command and run it in a terminal.',
  },
  refused: {
    title: 'The server refused the request.',
    next: 'Check the files and the values, then run it again. The command in a terminal says what is wrong.',
  },
};

const FAILURE_BY_STATUS: Record<number, ReadFailure> = {
  401: 'denied',
  403: 'denied',
  404: 'not-found',
  405: 'unavailable',
  413: 'too-large',
  422: 'refused',
  429: 'busy',
  504: 'timed-out',
};

/** What the web framework answers for a route that is not mounted: no reason of ours. */
const STOCK_NOT_FOUND = /^(404 )?not found$/i;

export function outcomeOfError(error: unknown): Exclude<ReadOutcome, { state: 'done' }> {
  // By name: an abort is a DOMException, which is not an Error in every runtime.
  const name = typeof error === 'object' && error !== null ? (error as { name?: unknown }).name : undefined;
  if (name === 'AbortError') return { state: 'cancelled' };
  if (name === 'TimeoutError') return { state: 'timed-out', message: (error as Error).message };
  if (error instanceof ServeApiError) {
    if (error.status === 404 && STOCK_NOT_FOUND.test(error.message.trim())) {
      return { state: 'unavailable', message: '' };
    }
    return { state: FAILURE_BY_STATUS[error.status] ?? 'error', message: error.message };
  }
  return { state: 'error', message: error instanceof Error ? error.message : String(error) };
}

export interface ReadOperationName {
  slug: string;
  path: string;
  /** Its name in the server's capability list. */
  capability: string;
}

/** The names of a command's read operation, as the server derives them from the command. */
export function readOperationOf(commandName: string): ReadOperationName {
  const slug = commandName.replace(/^nova /, '').trim().replaceAll(' ', '-');
  return { slug, path: `/api/console/read/${slug}`, capability: `console_read_${slug.replaceAll('-', '_')}` };
}

/**
 * The parameters a form sends for an operation. `fieldOf` names, for each parameter
 * the operation takes (in the server's spelling), the form field that holds it: the
 * two differ (the CLI's `--all` is the parameter `all_versions`). A field that is not
 * named, such as a path option or `--json`, never leaves the browser. An empty value
 * is left out; a set switch is `true`.
 */
export function readParams(
  cmd: CommandDef,
  values: Record<string, string>,
  fieldOf: Readonly<Record<string, string>>,
): Record<string, string | number | boolean | string[] | number[]> {
  const params: Record<string, string | number | boolean | string[] | number[]> = {};
  for (const [name, key] of Object.entries(fieldOf)) {
    const field = cmd.fields.find((f) => f.key === key);
    if (!field) continue;
    const raw = (values[key] ?? '').trim();
    if (field.type === 'toggle') {
      if (raw === 'true') params[name] = true;
    } else if (field.multiple) {
      const each = linesOf(values[key] ?? '');
      if (each.length) params[name] = field.type === 'number' ? each.map(Number) : each;
    } else if (raw !== '') {
      params[name] = field.type === 'number' ? Number(raw) : raw;
    }
  }
  return params;
}

interface RunDeps {
  post: (slug: string, params: Record<string, unknown>, signal?: AbortSignal) => Promise<ConsoleReadAnswer>;
  now: () => number;
}

/** Run one read operation. Every ending is an outcome; this does not throw. */
export async function runConsoleRead(
  slug: string,
  params: Record<string, unknown>,
  signal?: AbortSignal,
  deps: RunDeps = { post: api.consoleRead, now: () => performance.now() },
): Promise<ReadOutcome> {
  const started = deps.now();
  try {
    const answer = await deps.post(slug, params, signal);
    return { state: 'done', answer, seconds: (deps.now() - started) / 1000 };
  } catch (error) {
    return outcomeOfError(error);
  }
}
