/**
 * POSIX-shell quoting and splitting for the commands the dashboard writes for the user
 * to copy. No imports: any view can use it without pulling in a command registry.
 */

/** Characters a terminal acts on before the shell sees the quotes, or shows as nothing. */
const UNSEEN = /[\p{Cc}\p{Cf}\p{Cs}\p{Zl}\p{Zp}]/u;
const ESCAPES: Record<string, string> = {
  '\n': '\\n', '\t': '\\t', '\r': '\\r', '\\': '\\\\',
  "'": '\\047', '!': '\\041', // an older bash loses track of a quote, and expands the other
  '\0': '\\\\0', // no argument can hold it, and an escape for it would end the word there
};

/**
 * Shell quoting: bare when safe, else `'…'` with embedded `'` as `'\\''`.
 * A leading `=` is never safe: zsh replaces a bare `=name` with the path of `name`.
 * A value with a control character is `$'…'`, which bash and zsh read, with an escape for it.
 */
export function shellQuote(value: string): string {
  if (UNSEEN.test(value)) {
    const octal = (ch: string) => [...new TextEncoder().encode(ch)].map((b) => `\\${b.toString(8).padStart(3, '0')}`).join('');
    return `$'${[...value].map((ch) => ESCAPES[ch] ?? (UNSEEN.test(ch) ? octal(ch) : ch)).join('')}'`;
  }
  return /^[A-Za-z0-9_@%+=:,./-]+$/.test(value) && !value.startsWith('=') ? value : `'${value.replace(/'/g, `'\\''`)}'`;
}

/**
 * `shellQuote` for a path. A leading `~/` stays outside the quotes so that the shell
 * expands it: that is how a non-admin is shown a capsule path.
 */
export function quotePath(path: string): string {
  return path.length > 2 && path.startsWith('~/') ? `~/${shellQuote(path.slice(2))}` : shellQuote(path);
}

/** Whether `nova` would read this argument as an option. A lone `-` is not one. */
export function looksLikeOption(value: string): boolean {
  return value.length > 1 && value.startsWith('-');
}

/** A word of a command: a value, which is quoted, or a text made by `placeholder` or `pathWord`. */
export type CommandWord = string | { readonly literal: string };

/** `<name>`: a visible gap the reader fills in. Only plain characters, as it may stay unquoted. */
export function placeholder(name: string): CommandWord {
  return { literal: `<${name.replace(/[^\w .:@-]/g, '_')}>` };
}

/** The value, or a visible gap while there is none. */
export function orPlaceholder(value: string | null | undefined, name: string): CommandWord {
  return value?.trim() ? value : placeholder(name);
}

/** A path that may start with `~/`, or a visible gap while there is none. */
export function pathWord(path: string | null | undefined, name = 'capsule_dir'): CommandWord {
  if (!path?.trim()) return placeholder(name);
  return path.startsWith('~/') ? { literal: quotePath(path) } : path;
}

/** Whether a shell would read the `>` of this gap as a redirection to what follows it. */
const isLooseGap = (literal: string, isLast: boolean) => literal.startsWith('<') && !(isLast && literal.indexOf('>') === literal.length - 1);

/** `--flag`, or `--flag` with its value; a condition that does not hold is left out. */
export type CommandOption = `--${string}` | readonly [flag: `--${string}`, value: CommandWord] | false | null | undefined;

export interface CommandLine {
  args?: readonly CommandWord[];
  options?: readonly CommandOption[];
  /** Write the options before the arguments, as they always are when an argument starts with `-`. */
  optionsFirst?: boolean;
}

/**
 * One `nova` command line to copy. Every value is shell-quoted, whoever wrote it: a run id
 * or an asset name from the server is as untrusted as a typed one.
 *
 * `nova` reads a word that starts with `-` as an option unless it follows `--`, so when an
 * argument starts so, all arguments go last, after `--`. The value of an option needs
 * nothing: the word after the option is always its value.
 *
 * A gap is quoted unless it ends the line: pasted unfilled, `<a> b` would empty the file `b`.
 *
 * `tests/unit/copy-line-guard.test.ts` refuses a command line with a value that is not
 * built here.
 */
export function novaCommand(name: `nova ${string}`, { args = [], options = [], optionsFirst = false }: CommandLine): string {
  const optionWords = options.flatMap<CommandWord>((o) => (!o ? [] : typeof o === 'string' ? [o] : [...o]));
  const words = args.some((a) => typeof a === 'string' && looksLikeOption(a))
    ? [...optionWords, '--', ...args]
    : optionsFirst ? [...optionWords, ...args] : [...args, ...optionWords];
  const shown = words.map((w, i) => {
    if (typeof w === 'string') return shellQuote(w);
    return isLooseGap(w.literal, i === words.length - 1) ? `'${w.literal}'` : w.literal;
  });
  return [name, ...shown].join(' ');
}

export type SplitResult = { ok: true; argv: string[] } | { ok: false; error: string };

// Characters bash or zsh would interpret outside single quotes: operators, redirects,
// substitutions, globs (`*`, `?`, `[`), brace expansion (`{`) and history expansion (`!`).
// The builder emits a literal argument list, so it refuses them rather than silently
// changing their meaning.
const UNQUOTED_SPECIAL = new Set([';', '|', '&', '<', '>', '(', ')', '$', '`', '*', '?', '[', '{', '!']);
// Inside double quotes the shell still expands `$`, backticks and (interactive bash) `!`.
const DOUBLE_QUOTED_SPECIAL = new Set(['$', '`', '!']);
// Special only at the start of a word: `~` (tilde expansion), `#` (comment), `=` (zsh
// `=cmd` path expansion).
const WORD_START_SPECIAL = new Set(['~', '#', '=']);
const ASSIGNMENT_NAME = /^[A-Za-z_][A-Za-z0-9_]*$/;

/**
 * Split one command line into argv the way a POSIX shell would for plain words,
 * single quotes, double quotes and backslash escapes. Anything the shell would expand
 * or interpret is refused with an explanation, never passed through:
 *
 * - unquoted `;` `|` `&` `<` `>` `(` `)` `$` `*` `?` `[` `{` `!` and backticks, and `$`, a
 *   backtick or `!` inside double quotes;
 * - an unquoted `~`, `#` or `=` at the start of a word, and an unquoted `~` right after
 *   an unquoted `=` or `:` (bash expands `x=~/y`);
 * - a leading `NAME=value` environment assignment;
 * - line breaks and other control characters.
 */
export function splitCommandLine(input: string): SplitResult {
  // Newlines too: a multi-line paste is several commands, not one.
  if (/[\u0000-\u0008\u000a-\u001f\u007f]/.test(input)) {
    return { ok: false, error: 'The command contains a line break or control character. Enter a single command on one line.' };
  }
  const argv: string[] = [];
  let cur = '';
  let inToken = false;
  let quote: "'" | '"' | null = null;
  // Whether the current word has had any quoting or escaping so far (an assignment
  // needs an unquoted NAME), and the last character appended unquoted (null after a
  // quoted or escaped one).
  let wordQuoted = false;
  let prevUnquoted: string | null = null;
  for (let i = 0; i < input.length; i++) {
    const ch = input[i];
    if (quote === "'") {
      if (ch === "'") quote = null;
      else cur += ch;
      prevUnquoted = null;
      continue;
    }
    if (quote === '"') {
      if (ch === '"') {
        quote = null;
      } else if (ch === '\\' && i + 1 < input.length && ['"', '\\', '$', '`'].includes(input[i + 1])) {
        cur += input[++i];
      } else if (DOUBLE_QUOTED_SPECIAL.has(ch)) {
        return shellSyntax(ch);
      } else {
        cur += ch;
      }
      prevUnquoted = null;
      continue;
    }
    if (ch === ' ' || ch === '\t') {
      if (inToken) argv.push(cur);
      cur = '';
      inToken = false;
      wordQuoted = false;
      prevUnquoted = null;
      continue;
    }
    if (ch === "'" || ch === '"') {
      quote = ch;
      inToken = true;
      wordQuoted = true;
      continue;
    }
    if (ch === '\\') {
      if (i + 1 >= input.length) return { ok: false, error: 'The command ends with a lone backslash.' };
      cur += input[++i];
      inToken = true;
      wordQuoted = true;
      prevUnquoted = null;
      continue;
    }
    if (UNQUOTED_SPECIAL.has(ch)) return shellSyntax(ch);
    if (!inToken && WORD_START_SPECIAL.has(ch)) return shellSyntax(ch);
    if (ch === '~' && (prevUnquoted === '=' || prevUnquoted === ':')) return shellSyntax(ch);
    if (ch === '=' && argv.length === 0 && !wordQuoted && ASSIGNMENT_NAME.test(cur)) {
      return {
        ok: false,
        error:
          `The command starts with an environment assignment (${cur}=…). The builder would pass it as the program name. ` +
          `Export the variable before running the copied command, or put it in front of it: ${cur}=value nova capture …`,
      };
    }
    cur += ch;
    inToken = true;
    prevUnquoted = ch;
  }
  if (quote) return { ok: false, error: `The command has an unclosed ${quote === "'" ? 'single' : 'double'} quote.` };
  if (inToken) argv.push(cur);
  if (argv.length === 0) return { ok: false, error: 'Enter the command you want to capture, for example python agent.py.' };
  return { ok: true, argv };
}

function shellSyntax(ch: string): SplitResult {
  return {
    ok: false,
    error:
      `The command uses shell syntax (${ch}). The builder writes one literal command, so it cannot keep that meaning. ` +
      'Quote the character if it is part of an argument, or put the shell logic in a script and capture the script.',
  };
}
