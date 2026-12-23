/**
 * POSIX-shell quoting and splitting for the commands the dashboard writes for the user
 * to copy. No imports: any view can use it without pulling in a command registry.
 */

/**
 * POSIX-shell quoting: bare when safe, else `'…'` with embedded `'` as `'\\''`.
 * A leading `=` is never safe: zsh replaces a bare `=name` with the path of `name`.
 */
export function shellQuote(value: string): string {
  return /^[A-Za-z0-9_@%+=:,./-]+$/.test(value) && !value.startsWith('=') ? value : `'${value.replace(/'/g, `'\\''`)}'`;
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
