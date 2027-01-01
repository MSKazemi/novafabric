/**
 * Audit Bundle panel (`nova audit bundle`) — exemplar of the
 * PanelScaffold + useMutation pattern. Same API call and rendered result data
 * as the pre-split bespoke panel; only the chrome comes from the scaffold.
 */
import { useCallback, useState } from 'react';
import { api } from '../../../../lib/api';
import { useMutation } from '../../../../lib/useMutation';
import PanelScaffold from '../../PanelScaffold';
import RedactionRefusalHelp from '../../RedactionRefusalHelp';
import { isRedactionRefusal } from '../../../../lib/redactionRefusal';
import { Button } from '../../../ui/primitives';
import { AUDIT_PROFILE_IDS, DEFAULT_AUDIT_PROFILE } from './auditProfiles';
import { FIELD_EDGE } from '../../../../lib/fieldClass';
import { novaCommand } from '../../../../lib/shell';
import { useSpokenEnd } from '@/components/ui/useStartAnnouncement';
import { tenthPercent } from '../../../../lib/chartFormat';


export default function AuditBundlePanel() {
  const [profile, setProfile] = useState<string>(DEFAULT_AUDIT_PROFILE);

  const bundle = useMutation(
    () => api.auditBundle(profile),
    { silentSuccess: true, silentError: true },
  );
  const result = bundle.result;
  useSpokenEnd(bundle.pending, result && !bundle.error
    ? `Audit bundle: generated with a score of ${tenthPercent(result.overall_score)}%.` : null);
  const command = novaCommand('nova audit bundle', { options: [['--profile', profile], ['--output', 'audit-bundle.zip']] });

  const download = useCallback(() => {
    if (!result) return;
    const bytes = atob(result.content_base64);
    const arr = new Uint8Array(bytes.length);
    for (let i = 0; i < bytes.length; i++) arr[i] = bytes.charCodeAt(i);
    const blob = new Blob([arr], { type: 'application/zip' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url; a.download = result.filename; a.click();
    URL.revokeObjectURL(url);
  }, [result]);

  return (
    <PanelScaffold
      id="audit-bundle"
      title="Audit Bundle Export"
      subtitle={
        <>
          Package audit report + evidence into a ZIP — <code className="font-mono">nova audit bundle</code>
        </>
      }
      cli={command}
      form={
        <label className="block space-y-1">
          <span className="text-[10px] font-mono uppercase tracking-wider text-[var(--color-text-faint)]">Profile</span>
          <select
            value={profile}
            onChange={e => setProfile(e.target.value)}
            className={`${FIELD_EDGE} block text-xs rounded bg-[var(--color-bg-sunken)] px-2 py-1.5 font-mono`}
          >
            {AUDIT_PROFILE_IDS.map(p => <option key={p} value={p}>{p}</option>)}
          </select>
        </label>
      }
      onSubmit={() => void bundle.run()}
      submitLabel="Generate bundle"
      pending={bundle.pending}
      error={bundle.error}
    >
      {isRedactionRefusal(bundle.error) && (
        <RedactionRefusalHelp
          command={novaCommand('nova audit bundle', {
            options: [['--profile', profile], ['--output', 'audit-bundle.zip'], '--allow-unsafe-skips'],
          })}
        />
      )}
      {result?.status_meaning && (
        <p className="text-[10px] text-[var(--color-text-faint)]">{result?.status_meaning}</p>
      )}
      {result && (
        <div className="flex items-center gap-3 rounded border border-[var(--color-status-success)] bg-[color-mix(in_oklab,var(--color-status-success)_5%,transparent)] px-3 py-2">
          <span className="text-[var(--color-status-success)] text-sm">↓</span>
          <div className="flex-1 min-w-0">
            <p className="text-xs font-mono text-[var(--color-text)] truncate">{result.filename}</p>
            <p className="text-[10px] text-[var(--color-text-faint)]">
              {(result.size_bytes / 1024).toFixed(1)} KB · score {tenthPercent(result.overall_score)}% · {result.profile}
            </p>
          </div>
          <Button variant="primary" size="sm" onClick={download} className="font-mono">download</Button>
        </div>
      )}
    </PanelScaffold>
  );
}
