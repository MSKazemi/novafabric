import { useCopyText } from '../../../lib/useCopyText';
import { useState, useCallback, useId, useMemo, useRef, Fragment } from 'react';
import { clsx } from 'clsx';
import { commandParts, commandLineError, JOURNEY_LABELS, type CommandDef, type CommandField, type Journey } from './commandRegistry';
import { publicSiteUrl } from '../../../lib/links';
import { FIELD_EDGE } from '../../../lib/fieldClass';
import { READ_OPERATIONS, readOperationOf, type ReadOperationEntry } from './consoleRead';
import RunOnServer from './RunOnServer';
import { UPLOAD_OPERATIONS, fileFields, type ChosenFile, type ChosenFiles, type UploadOperationEntry } from './consoleUpload';
import FileChooser from './FileChooser';
import RunIdInput from './RunIdInput';
import { useCapabilityState, type CapabilityState } from '../../../lib/featureGate';
import { ErrorBox } from '../helpers';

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

const FIELD_NAME = 'block text-xs font-medium text-[var(--color-text-muted)] mb-1';
const NOTHING_SET: Readonly<Record<string, string>> = {};

// CommandsTab renders this with key={selected.id} so React remounts on command
// change — no manual reset logic needed.
export default function CommandBuilder({ cmd }: { cmd: CommandDef }) {
  // Undefined for a command no server can run: most of them.
  const operation: ReadOperationEntry | undefined = READ_OPERATIONS[cmd.name] ?? UPLOAD_OPERATIONS[cmd.name];
  return operation ? <ReadCommandForm cmd={cmd} operation={operation} /> : <CommandForm cmd={cmd} />;
}

/** The form of a command a server may run: it asks the server about that one operation. */
function ReadCommandForm({ cmd, operation }: { cmd: CommandDef; operation: ReadOperationEntry }) {
  const served = useCapabilityState(readOperationOf(cmd.name).capability);
  return <CommandForm cmd={cmd} operation={operation} served={served.state} />;
}

function CommandForm({
  cmd,
  operation,
  served,
}: {
  cmd: CommandDef;
  operation?: ReadOperationEntry;
  served?: CapabilityState['state'];
}) {
  const [typed, setValues] = useState<Record<string, string>>(() => initialValues(cmd));
  const clip = useCopyText();
  const copyState = clip.stateOf();
  const copied = copyState === 'copied';
  // Where the server can run the command, its line must print what Run shows: the
  // switches that make the terminal print that JSON are set, and shown as set.
  const set = operation && served === 'available' ? operation.sameAsCli : NOTHING_SET;
  // A check of files you hold: each file is chosen here, and the command line names it.
  const uploadOperation: UploadOperationEntry | undefined =
    served === 'available' ? UPLOAD_OPERATIONS[cmd.name] : undefined;
  const takesFile = uploadOperation ? fileFields(uploadOperation) : NOTHING_SET;
  const [picked, setPicked] = useState<ChosenFiles>({});
  const picks = useRef(0);
  const chosen: ChosenFiles = uploadOperation ? picked : {};
  const named = Object.fromEntries(Object.entries(chosen).map(([key, { file }]) => [key, file.name]));
  const values: Record<string, string> = { ...typed, ...named, ...set };
  const upload = useMemo(
    () => (uploadOperation ? { operation: uploadOperation, chosen: picked } : undefined),
    [uploadOperation, picked],
  );

  const choose = useCallback((key: string, file: File | null) => {
    picks.current += 1;
    const next: ChosenFile | null = file ? { file, pick: picks.current } : null;
    setPicked((prev) => {
      const rest = Object.fromEntries(Object.entries(prev).filter(([name]) => name !== key));
      return next ? { ...rest, [key]: next } : rest;
    });
    // The name of the file replaced whatever was typed: removing it leaves the field empty.
    setValues((prev) => ({ ...prev, [key]: '' }));
  }, []);

  const parts = commandParts(cmd, values);
  const preview = parts.map((p) => p.text).join(' ');
  const error = commandLineError(cmd, values);
  const missing = parts.flatMap((p) => (p.missing ? [p.missing.label] : []));
  const blockedId = useId();

  const handleCopy = useCallback(() => clip.copy(preview), [preview, clip.copy]);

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
          {copied ? '✓ Copied' : copyState === 'failed' ? 'Copy failed' : '⎘ Copy'}
        </button>
      </div>

      <span className="sr-only" aria-live="polite">{clip.message}</span>
      {missing.length > 0 && (
        <p id={blockedId} data-testid="copy-blocked" className="text-xs text-[var(--color-state-partial)] leading-relaxed">
          Copy is off until you fill in: {inWords(missing)}.
        </p>
      )}

      {error && (
        <ErrorBox size="compact" message={error} />
      )}

      {/* Fields */}
      <div className="space-y-4">
        {cmd.fields.map((field: CommandField) => {
          // Skip fields whose visibility condition is not met
          if (field.visibleWhen && values[field.visibleWhen.field] !== field.visibleWhen.value) {
            return null;
          }
          const fieldName = (
            <>
              <span className="font-mono">{field.label}</span>
              {field.required && (
                <span className="ml-1.5 text-[var(--color-status-failure)] text-[10px]">required</span>
              )}
            </>
          );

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

              {/* A checkbox has its own label below; a second one would name it twice. */}
              {field.type === 'toggle' ? (
                <span id={`cmd-name-${field.key}`} className={FIELD_NAME}>{fieldName}</span>
              ) : (
                <label htmlFor={`cmd-field-${field.key}`} className={FIELD_NAME}>{fieldName}</label>
              )}

              {field.type === 'select' && (
                <select
                  id={`cmd-field-${field.key}`}
                  disabled={field.key in set}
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
                    aria-labelledby={`cmd-name-${field.key} cmd-hint-${field.key}`}
                    type="checkbox"
                    disabled={field.key in set}
                    checked={values[field.key] === 'true'}
                    onChange={(e) => setField(field.key, e.target.checked ? 'true' : '')}
                    className="accent-[var(--color-accent)] w-3.5 h-3.5"
                  />
                  <span id={`cmd-hint-${field.key}`} className="text-xs text-[var(--color-text-muted)]">
                    {field.offFlag ? `On by default. Clear it to write ${field.offFlag}.` : 'Enable'}
                  </span>
                </label>
              )}

              {(field.type === 'text' || field.type === 'number') && (() => {
                // A run id is picked from the runs the server lists, or typed.
                if (served === 'available' && operation?.params.run_id === field.key) {
                  return (
                    <RunIdInput
                      id={`cmd-field-${field.key}`}
                      value={values[field.key] ?? ''}
                      onChange={(value) => setField(field.key, value)}
                      // A check that reads a run only when one is named.
                      optional={uploadOperation !== undefined && !uploadOperation.required?.includes('run_id')}
                    />
                  );
                }
                if (field.multiple) {
                  return (
                    <textarea
                      id={`cmd-field-${field.key}`}
                      rows={2}
                      disabled={field.key in set || field.key in named}
                      value={values[field.key] ?? ''}
                      onChange={(e) => setField(field.key, e.target.value)}
                      placeholder={field.required ? '(required, one value per line)' : '(optional, one value per line)'}
                      className={`${FIELD_EDGE} w-full rounded bg-[var(--color-bg-raised)] px-3 py-1.5 text-sm font-mono text-[var(--color-text)] placeholder:text-[var(--color-text-faint)] focus:outline-none`}
                    />
                  );
                }
                const listId = field.type === 'text' && 'suggestions' in field && field.suggestions?.length
                  ? `datalist-${field.key}`
                  : undefined;
                return (
                  <>
                    <input
                      id={`cmd-field-${field.key}`}
                      type={field.type}
                      list={listId}
                      disabled={field.key in set || field.key in named}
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

              {field.key in takesFile && (
                <FileChooser
                  id={`cmd-file-${field.key}`}
                  label={field.label}
                  chosen={field.key in chosen}
                  onChoose={(file) => choose(field.key, file)}
                />
              )}

              <p className="mt-1 text-[11px] text-[var(--color-text-faint)]">
                {field.hint}
                {field.key in set && ' Set here, so that the command line prints what Run shows.'}
              </p>
            </div>
          );
        })}
      </div>

      {/* Native tab note */}
      {cmd.nativeTabNote && (
        <p className="text-[11px] text-[var(--color-text-faint)] italic">{cmd.nativeTabNote}</p>
      )}

      {/* Layer C: copy only, unless this server can run the command as a read (experimental). */}
      {operation && served ? (
        <RunOnServer
          cmd={cmd}
          values={values}
          operation={operation}
          served={served}
          command={preview}
          // A check of files says itself what it needs: the command line also wants
          // values, such as a directory, that Run never sends.
          blocked={error !== null || (!upload && missing.length > 0)}
          blockedId={!upload && missing.length > 0 ? blockedId : undefined}
          copyOnly={copyOnly}
          upload={upload}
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
