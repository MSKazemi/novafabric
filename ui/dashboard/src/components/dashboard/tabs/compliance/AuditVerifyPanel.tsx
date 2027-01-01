/**
 * Audit Verify panel (`nova audit verify`) — exemplar of the
 * PanelScaffold + useMutation pattern. Same API call and rendered result data
 * as the pre-split bespoke panel; only the chrome comes from the scaffold.
 * A client-side JSON.parse failure surfaces through the same error box.
 */
import { useAskedFor } from '../../../../lib/useAskedFor';
import { useState } from 'react';
import { clsx } from 'clsx';
import { api } from '../../../../lib/api';
import { useMutation } from '../../../../lib/useMutation';
import { auditReportFile, saveNote } from '../../../../lib/savedFile';
import { novaCommand } from '../../../../lib/shell';
import CliEquivalent from '../../../ui/CliEquivalent';
import PanelScaffold from '../../PanelScaffold';
import { FIELD_EDGE } from '../../../../lib/fieldClass';
import OperationStatus from '@/components/ui/OperationStatus';
import { tenthPercent } from '../../../../lib/chartFormat';

export default function AuditVerifyPanel() {
  const [reportJson, setReportJson] = useState('');
  const asked = useAskedFor([reportJson]);

  const verify = useMutation(
    async () => {
      asked.remember();
      const parsed: unknown = JSON.parse(reportJson.trim());
      return api.auditVerify(parsed as Record<string, unknown>);
    },
    { silentSuccess: true, silentError: true },
  );
  const result = asked.matches ? verify.result : null;
  const file = auditReportFile(reportJson);

  return (
    <PanelScaffold
      id="audit-verify"
      title="Audit Report Verify"
      subtitle={
        <>
          Validate an AuditReport JSON against the schema — <code className="font-mono">nova audit verify</code>
        </>
      }
      form={
        <textarea
          aria-label="AuditReport JSON"
          value={reportJson}
          onChange={e => setReportJson(e.target.value)}
          placeholder='{"report_id": "...", "profile": "nist-ai-rmf", ...}'
          rows={5}
          className={`${FIELD_EDGE} w-full text-xs rounded bg-[var(--color-bg-sunken)] px-2.5 py-1.5 font-mono focus:outline-none`}
        />
      }
      onSubmit={() => void verify.run()}
      submitLabel="Verify"
      submitDisabled={!reportJson.trim()}
      pending={verify.pending}
      error={verify.error}
    >
      <CliEquivalent command={novaCommand('nova audit verify', { args: [file] })} note={saveNote('the report', file)} />
      <OperationStatus busy={verify.pending} name="Audit report check" done={result ? (result.valid ? 'Audit report check: the report is well-formed.' : 'Audit report check: the report is malformed.') : null} />
      {result && (
        <div className="space-y-1.5">
          <div className="flex items-center gap-2">
            <span className={clsx(
              'text-[9px] font-mono uppercase tracking-wider px-1.5 py-0.5 rounded',
              result.valid
                ? 'text-[var(--color-status-success)] bg-[color-mix(in_oklab,var(--color-status-success)_10%,transparent)]'
                : 'text-[var(--color-status-failure)] bg-[color-mix(in_oklab,var(--color-status-failure)_10%,transparent)]',
            )}>
              {result.valid ? 'well-formed' : 'malformed'}
            </span>
            {result.report_id && <span className="text-[10px] font-mono text-[var(--color-text-faint)]">{result.report_id}</span>}
            {result.profile && <span className="text-[10px] font-mono text-[var(--color-text-faint)]">{result.profile}</span>}
            {result.overall_score !== undefined && (
              <span className="text-[10px] font-mono text-[var(--color-text-faint)]">{tenthPercent(result.overall_score)}%</span>
            )}
          </div>
          {result.status_meaning && (
            <p className="text-[10px] text-[var(--color-text-faint)]">{result.status_meaning}</p>
          )}
          {result.note && (
            <p className="text-[10px] text-[var(--color-text-faint)]">{result.note}</p>
          )}
          {result.errors.length > 0 && (
            <ul className="space-y-0.5">
              {result.errors.map((e, i) => (
                <li key={i} className="text-[10px] font-mono text-[var(--color-status-failure)]">• {e}</li>
              ))}
            </ul>
          )}
        </div>
      )}
    </PanelScaffold>
  );
}
