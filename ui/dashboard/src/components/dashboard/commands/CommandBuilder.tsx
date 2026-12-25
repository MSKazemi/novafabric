import { useState, useCallback, useId, Fragment } from 'react';
import { clsx } from 'clsx';
import { commandParts, commandLineError, JOURNEY_LABELS, type CommandDef, type CommandField, type Journey } from './commandRegistry';
import { publicSiteUrl } from '../../../lib/links';
import { FIELD_EDGE } from '../../../lib/fieldClass';
import { READ_OPERATIONS, type ReadOperationEntry } from './consoleRead';
import RunOnServer from './RunOnServer';

const JOURNEY_BADGE: Record<Journey, string> = {
  debug:  'text-[var(--color-accent)] bg-[color-mix(in_oklab,var(--color-accent)_12%,transparent)]',
  govern: 'text-[var(--color-status-pending)] bg-[color-mix(in_oklab,var(--color-status-pending)_12%,transparent)]',
  audit:  'text-[var(--color-edge-attested-by)] bg-[color-mix(in_oklab,var(--color-edge-attested-by)_12%,transparent)]',
  infra:  'text-[var(--color-text-faint)] bg-[var(--color-bg-sunken)]',
};

function initialValues(cmd: CommandDef): Record<string, string> {
  return Object.fromEntries(
    cmd.fields.map((f) => [f.key, f.defaultValue ?? '']),
  );
}

/** `a`, `a and b`, `a, b and c`. */
function inWords(names: string[]): string {
  return names.length > 1 ? `${names.slice(0, -1).join(', ')} and ${names[names.length - 1]}` : names.join('');
}

// CommandsTab renders this with key={selected.id} so React remounts on command
// change — no manual reset logic needed.
export default function CommandBuilder({ cmd }: { cmd: CommandDef }) {
  const [values, setValues] = useState<Record<string, string>>(() => initialValues(cmd));
  const [copied, setCopied] = useState(false);

  const parts = commandParts(cmd, values);
  const preview = parts.map((p) => p.text).join(' ');
  const error = commandLineError(cmd, values);
  const missing = parts.flatMap((p) => (p.missing ? [p.missing.label] : []));
  const blockedId = useId();
  // Undefined for a command no server can run: most of them.
  const operation: ReadOperationEntry | undefined = READ_OPERATIONS[cmd.name];

  const handleCopy = useCallback(async () => {
    try {
      await navigator.clipboard.writeText(preview);
      setCopied(true);
      setTimeout(() => setCopied(false), 1800);
    } catch {
      /* clipboard denied */
    }
  }, [preview]);

  const setField = useCallback((key: string, val: string) => {
    setValues((prev) => ({ ...prev, [key]: val }));
  }, []);

  const copyOnly = (
      <div className="rounded border border-[color-mix(in_oklab,var(--color-status-pending)_30%,transparent)] bg-[color-mix(in_oklab,var(--color-status-pending)_6%,transparent)] px-4 py-3 text-xs text-[var(--color-text-muted)] leading-relaxed">
        <strong className="text-[var(--color-text)]">Copy only</strong> — the dashboard does not execute commands directly (Layer C, per ADR-0027). Run the copied command in your terminal. The Runs tab auto-refreshes when the result appears.
      </div>
  );

  return (
    <div className="sm:flex-1 min-w-0 overflow-y-auto p-6 space-y-5">
      {/* Header */}
      <div>
        <div className="flex flex-wrap items-center gap-2 mb-1">
          <h2 className="text-base font-semibold text-[var(--color-text)] font-mono">{cmd.name}</h2>
          <span className={clsx(
            'text-[9px] uppercase tracking-wider px-2 py-px rounded font-medium',
            JOURNEY_BADGE[cmd.journey],
          )}>
            {JOURNEY_LABELS[cmd.journey]}
          </span>
        </div>
        <p className="text-sm text-[var(--color-text-muted)] leading-relaxed">{cmd.description}</p>
      </div>

      {/* Live command preview */}
      <div className="rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-sunken)] p-3 flex items-start gap-3">
        <span aria-hidden="true" className="text-[var(--color-accent)] font-mono text-sm shrink-0 mt-px">$</span>
        <code data-testid="command-preview" className="flex-1 text-sm font-mono text-[var(--color-text)] break-all leading-relaxed">
          {parts.map((part, i) => (
            <Fragment key={i}>
              {i > 0 && ' '}
              {part.missing
                ? <span className="text-[var(--color-state-partial)] underline decoration-dashed underline-offset-4">{part.text}</span>
                : part.text}
            </Fragment>
          ))}
        </code>
        <button
          onClick={handleCopy}
          disabled={error !== null || missing.length > 0}
          aria-label="Copy command to clipboard"
          aria-describedby={missing.length > 0 ? blockedId : undefined}
          className={clsx(
            'shrink-0 text-xs px-3 py-1.5 rounded border transition-colors disabled:opacity-40 disabled:cursor-not-allowed',
            copied
              ? 'border-[color-mix(in_oklab,var(--color-status-success)_40%,transparent)] text-[var(--color-status-success)] bg-[color-mix(in_oklab,var(--color-status-success)_10%,transparent)]'
              : 'border-[var(--color-border)] text-[var(--color-text-muted)] hover:text-[var(--color-text)] hover:border-[var(--color-accent)]',
          )}
        >
          {copied ? '✓ Copied' : '⎘ Copy'}
        </button>
      </div>

      {missing.length > 0 && (
        <p id={blockedId} data-testid="copy-blocked" className="text-xs text-[var(--color-state-partial)] leading-relaxed">
          Copy is off until you fill in: {inWords(missing)}.
        </p>
      )}

      {error && (
        <p role="alert" className="text-xs text-[var(--color-status-failure)] leading-relaxed">{error}</p>
      )}

      {/* Fields */}
      <div className="space-y-4">
        {cmd.fields.map((field: CommandField) => {
          // Skip fields whose visibility condition is not met
          if (field.visibleWhen && values[field.visibleWhen.field] !== field.visibleWhen.value) {
            return null;
          }

          return (
            <div key={field.key}>
              {/* Section divider */}
              {field.sectionBefore && (
                <div className="pt-2 pb-1">
                  <span className="text-[10px] font-medium uppercase tracking-wider text-[var(--color-text-faint)]">
                    {field.sectionBefore}
                  </span>
                  <hr className="mt-1 border-[var(--color-border)]" />
                </div>
              )}

              <label htmlFor={`cmd-field-${field.key}`} className="block text-xs font-medium text-[var(--color-text-muted)] mb-1">
                <span className="font-mono">{field.label}</span>
                {field.required && (
                  <span className="ml-1.5 text-[var(--color-status-failure)] text-[10px]">required</span>
                )}
              </label>

              {field.type === 'select' && (
                <select
                  id={`cmd-field-${field.key}`}
                  value={values[field.key] ?? field.defaultValue ?? ''}
                  onChange={(e) => setField(field.key, e.target.value)}
                  className={`${FIELD_EDGE} w-full rounded bg-[var(--color-bg-raised)] px-3 py-1.5 text-sm text-[var(--color-text)] focus:outline-none`}
                >
                  {/* Without it a select with no default shows its first choice while the command has none. */}
                  {!field.options.includes(field.defaultValue ?? '') && <option value="">Choose a value</option>}
                  {field.options.map((o) => (
                    <option key={o} value={o}>{o}</option>
                  ))}
                </select>
              )}

              {field.type === 'toggle' && (
                <label className="flex items-center gap-2 cursor-pointer">
                  <input
                    id={`cmd-field-${field.key}`}
                    type="checkbox"
                    checked={values[field.key] === 'true'}
                    onChange={(e) => setField(field.key, e.target.checked ? 'true' : '')}
                    className="accent-[var(--color-accent)] w-3.5 h-3.5"
                  />
                  <span className="text-xs text-[var(--color-text-muted)]">
                    {field.offFlag ? `On by default. Clear it to write ${field.offFlag}.` : 'Enable'}
                  </span>
                </label>
              )}

              {(field.type === 'text' || field.type === 'number') && (() => {
                const listId = field.type === 'text' && 'suggestions' in field && field.suggestions?.length
                  ? `datalist-${field.key}`
                  : undefined;
                return (
                  <>
                    <input
                      id={`cmd-field-${field.key}`}
                      type={field.type}
                      list={listId}
                      value={values[field.key] ?? ''}
                      onChange={(e) => setField(field.key, e.target.value)}
                      placeholder={field.required ? '(required)' : '(optional)'}
                      className={`${FIELD_EDGE} w-full rounded bg-[var(--color-bg-raised)] px-3 py-1.5 text-sm font-mono text-[var(--color-text)] placeholder:text-[var(--color-text-faint)] focus:outline-none`}
                    />
                    {listId && (
                      <datalist id={listId}>
                        {'suggestions' in field && field.suggestions?.map((s) => (
                          <option key={s} value={s} />
                        ))}
                      </datalist>
                    )}
                  </>
                );
              })()}

              <p className="mt-1 text-[11px] text-[var(--color-text-faint)]">{field.hint}</p>
            </div>
          );
        })}
      </div>

      {/* Native tab note */}
      {cmd.nativeTabNote && (
        <p className="text-[11px] text-[var(--color-text-faint)] italic">{cmd.nativeTabNote}</p>
      )}

      {/* Layer C: copy only, unless this server can run the command as a read (experimental). */}
      {operation ? (
        <RunOnServer
          cmd={cmd}
          values={values}
          operation={operation}
          blocked={error !== null || missing.length > 0}
          blockedId={missing.length > 0 ? blockedId : undefined}
          copyOnly={copyOnly}
        />
      ) : copyOnly}

      {/* Docs link — external: the wheel ships no docs pages (ADR-0299) */}
      <a
        href={publicSiteUrl(cmd.docsPath)}
        target="_blank"
        rel="noopener noreferrer"
        className="inline-flex items-center gap-1 text-[11px] text-[var(--color-text-faint)] hover:text-[var(--color-text-muted)] transition-colors"
      >
        ↗ Full reference for {cmd.name}
      </a>
    </div>
  );
}
