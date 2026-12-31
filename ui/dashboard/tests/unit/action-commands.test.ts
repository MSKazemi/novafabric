// @vitest-environment node
/**
 * Every action of the console that sends something to the server has its CLI equivalent on
 * screen, or a stated reason why the CLI has none. A new write in `lib/api.ts` fails here
 * until it is given one or the other.
 */
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { parseAst } from 'vite';
import { describe, expect, it } from 'vitest';
import { commandOf, children, lines, SRC, type Node } from './shownCommands';

/** `[command, file that shows it]`, or why there is no command to show. */
type Equivalent = [command: string, file: string] | string;

const DIALOGS = 'components/dashboard/tabs/registry/LifecycleDialogs.tsx';
const RUN_ACTIONS = 'components/dashboard/tabs/runs/actionMeta.ts';
const KG = 'components/dashboard/tabs/kg/';
const COMPLIANCE = 'components/dashboard/tabs/compliance/';
const TABS = 'components/dashboard/tabs/';

const ACTIONS: Record<string, Equivalent> = {
  consoleRead: 'the Commands form above the result shows the command it runs',
  submitScore: ['nova score submit', `${TABS}eval/SubmitScoreForm.tsx`],
  runQuery: ['nova query', `${TABS}AnalyticsTab.tsx`],
  saveView: ['nova view save', `${TABS}runs/RunsSavedViewsBar.tsx`],
  deleteView: ['nova view rm', `${TABS}runs/RunsSavedViewsBar.tsx`],
  validateDashboardDocument: ['nova dashboard validate', 'components/dashboard/dashboards/DashboardEditor.tsx'],
  applyDashboardDocument: ['nova dashboard apply', 'components/dashboard/dashboards/DashboardEditor.tsx'],
  costAttribute: ['nova cost attribute', 'components/dashboard/CostToolsPanel.tsx'],
  costFairness: ['nova cost fairness', 'components/dashboard/CostToolsPanel.tsx'],
  costUsageBreakdown: ['nova cost usage-breakdown', 'components/dashboard/CostToolsPanel.tsx'],
  registerAsset: ['nova register', DIALOGS],
  evalAsset: ['nova eval agent', DIALOGS],
  promoteAsset: ['nova promote direct', DIALOGS],
  rollbackAsset: ['nova rollback', DIALOGS],
  unregisterAsset: ['nova unregister', DIALOGS],
  approveAsset: ['nova approve', `${TABS}registry/ApprovalsDialog.tsx`],
  exportEvidenceCart: 'one bundle of several runs, signed with the server key: no command does the same '
    + '(`nova evidence export-selection` also needs the list of every run in scope)',
  previewEvidenceCart: 'the preview of that export',
  exportEvidence: ['nova export-evidence', RUN_ACTIONS],
  forensicReplay: ['nova replay', RUN_ACTIONS],
  dryRunReplay: ['nova replay', RUN_ACTIONS],
  semanticReplay: ['nova replay', RUN_ACTIONS],
  exactReplay: ['nova replay', RUN_ACTIONS],
  redact: ['nova redact', RUN_ACTIONS],
  validateRun: ['nova validate', `${TABS}runs/RunList.tsx`],
  deleteRun: ['nova capsule delete', RUN_ACTIONS],
  verifyEvidence: ['nova verify', 'components/evidence/EvidenceDetail.tsx'],
  mintEvidenceDownloadTicket: 'part of the download itself: it makes the one-time link',
  createHold: ['nova hold create', `${TABS}HoldsTab.tsx`],
  releaseHold: ['nova hold release', `${TABS}HoldsTab.tsx`],
  checkPolicy: 'one request checked as the form has it: no command does that (`nova policy test` runs the Rego tests)',
  issueToken: 'an access token of the running `nova serve`: no command issues one',
  revokeToken: 'an access token of the running `nova serve`: no command revokes one',
  sealVerify: ['nova seal verify', `${TABS}seal/ProposalsPanel.tsx`],
  sealBypass: ['nova seal bypass', `${TABS}seal/BypassSodPanel.tsx`],
  sigstoreSign: ['nova seal sign', `${TABS}seal/SigstoreSignPanel.tsx`],
  sigstoreVerify: ['nova verify', `${TABS}seal/SigstoreVerifyPanel.tsx`],
  auditReport: ['nova audit map', `${COMPLIANCE}AuditPanel.tsx`],
  exportExaminer: ['nova export-examiner bagit', `${COMPLIANCE}ExaminerPanel.tsx`],
  captureLevelSet: ['nova policy capture-level set', `${TABS}PolicyTab.tsx`],
  erasureRequest: ['nova pii erase', `${COMPLIANCE}GdprErasurePanel.tsx`],
  capsuleVerify: ['nova verify', `${TABS}seal/CapsuleVerifyPanel.tsx`],
  registerFromSuggestion: ['nova register', `${TABS}registry/SuggestionsPanels.tsx`],
  kgInit: ['nova kg init', `${KG}KGInitPanel.tsx`],
  kgIngest: ['nova kg ingest', `${KG}KGIngestPanel.tsx`],
  kgDetect: ['nova kg detect', `${KG}LineageAnalysisPanel.tsx`],
  kgAttackPath: ['nova kg attack-path', `${KG}LineageAnalysisPanel.tsx`],
  kgBlastRadius: ['nova kg blast-radius', `${KG}LineageAnalysisPanel.tsx`],
  kgIngestAll: ['nova kg ingest', `${KG}KGIngestAllPanel.tsx`],
  kgEntityQueueApprove: ['nova kg entity-queue approve', `${KG}EntityQueuePanel.tsx`],
  kgEntityQueueReject: ['nova kg entity-queue reject', `${KG}EntityQueuePanel.tsx`],
  kgAliasRegister: ['nova kg alias register', `${KG}KGAliasPanel.tsx`],
  validateDistributed: ['nova run validate-distributed', `${TABS}runs/RunInspector.tsx`],
  policyTest: ['nova policy test', `${TABS}PolicyTab.tsx`],
  auditBundle: ['nova audit bundle', `${COMPLIANCE}AuditBundlePanel.tsx`],
  auditVerify: ['nova audit verify', `${COMPLIANCE}AuditVerifyPanel.tsx`],
  mcpScan: ['nova mcp scan', `${TABS}infra/MCPScanPanel.tsx`],
  mcpRiskReport: ['nova mcp risk-report', `${TABS}infra/MCPRiskReportPanel.tsx`],
  validateSpec: ['nova validate', `${TABS}registry/SpecPanels.tsx`],
  assignRole: ['nova server assign-role', `${TABS}admin/RoleManagementPanel.tsx`],
  revokeRole: ['nova server revoke-role', `${TABS}admin/RoleManagementPanel.tsx`],
  capsuleMigrate: ['nova migrate', `${TABS}admin/DatabaseOpsPanel.tsx`],
  lineageImport: ['nova lineage import', `${TABS}LineageTab.tsx`],
  evalCompare: ['nova eval compare', `${TABS}governance/EvalComparePanel.tsx`],
  evalRun: ['nova eval run', `${TABS}EvalTab.tsx`],
  euaiactExport: ['nova euaiact export', `${TABS}governance/EuAiActExportPanel.tsx`],
  exportRoCrate: ['nova export-rocrate', `${COMPLIANCE}RoCrateExportPanel.tsx`],
  exportProvJson: ['nova lineage export-prov', `${TABS}LineageTab.tsx`],
  exportC2pa: ['nova export-c2pa', `${COMPLIANCE}C2paExportPanel.tsx`],
  exportRopa: ['nova export-ropa', `${COMPLIANCE}RoPAExportPanel.tsx`],
  exportAibom: ['nova export-aibom', `${COMPLIANCE}AIBOMExportPanel.tsx`],
  exportNistRmf: ['nova export-nist-rmf', `${COMPLIANCE}NISTRMFExportPanel.tsx`],
  exportHipaaProof: ['nova export-hipaa-proof', `${COMPLIANCE}HIPAAProofPanel.tsx`],
  piiErase: ['nova pii erase', `${COMPLIANCE}PiiErasePanel.tsx`],
  policySign: ['nova policy sign', `${TABS}PolicyTab.tsx`],
  classifyManual: ['nova classify run', `${TABS}governance/ManualClassifyPanel.tsx`],
  aibomGenerate: ['nova aibom generate', `${COMPLIANCE}AibomGeneratePanel.tsx`],
  ingestCapsule: ['nova ingest-capsule', `${TABS}admin/IngestCapsulePanel.tsx`],
  incidentOpen: ['nova incident open', 'components/dashboard/incidents/IncidentOpenForm.tsx'],
  incidentTransition: ['nova incident status', `${TABS}IncidentsTab.tsx`],
  evidenceBind: ['nova evidence bind', 'components/evidence/RunEvidence.tsx'],
  ratchetInit: ['nova seal ratchet init', `${TABS}seal/RatchetPanel.tsx`],
  ratchetRotate: ['nova seal ratchet rotate', `${TABS}seal/RatchetPanel.tsx`],
  exportSystemCard: ['nova export-system-card', `${TABS}StorageTab.tsx`],
  rebuildMetadataDb: ['nova rebuild-metadata-db', `${TABS}StorageTab.tsx`],
  reindexRuns: ['nova ingest-capsule', `${TABS}infra/MaintenanceCard.tsx`],
  topologySeed: 'seeds the live topology view of the running console: no command does that',
};

/** For a button with no command: the file that says so to the person. */
const SAID_IN: Record<string, string> = {
  exportEvidenceCart: 'components/dashboard/EvidenceCartPanel.tsx',
  checkPolicy: `${TABS}PolicyTab.tsx`,
  issueToken: `${TABS}admin/TokensPanel.tsx`,
  revokeToken: `${TABS}admin/TokensPanel.tsx`,
  topologySeed: `${TABS}infra/MaintenanceCard.tsx`,
};

/** The helpers of `lib/api.ts` that send a POST or a DELETE. */
const SENDERS = new Set(['postJson', 'postReplay', 'postCart', 'deleteRequest']);

function sends(n: Node): boolean {
  if (n.type === 'CallExpression' && (n.callee as Node).type === 'Identifier' && SENDERS.has((n.callee as unknown as { name: string }).name)) return true;
  return children(n).some(sends);
}

/** The names of the `api` object's members that send. */
function readWrites(): string[] {
  const found: string[] = [];
  const walk = (n: Node) => {
    if (n.type === 'VariableDeclarator' && (n.id as unknown as { name: string }).name === 'api') {
      for (const p of (n.init as unknown as { properties: Node[] }).properties) {
        if (p.type === 'Property' && sends(p.value as Node)) found.push((p.key as unknown as { name: string }).name);
      }
    }
    children(n).forEach(walk);
  };
  walk(parseAst(readFileSync(join(SRC, 'lib/api.ts'), 'utf8'), { lang: 'ts' }) as unknown as Node);
  return found;
}

const WRITES = readWrites();

describe('every write of the console', () => {
  it('has a CLI equivalent or a reason for none', () => {
    expect(WRITES.filter((name) => !(name in ACTIONS))).toEqual([]);
    expect(Object.keys(ACTIONS).filter((name) => !WRITES.includes(name))).toEqual([]);
  });

  it('says on screen that there is none', () => {
    const silent = Object.entries(SAID_IN).filter(([action, file]) =>
      typeof ACTIONS[action] !== 'string' || !/<NoCliCommand\b|No CLI command/.test(readFileSync(join(SRC, file), 'utf8')));
    expect(silent).toEqual([]);
  });

  it('shows the command where the action is', () => {
    const missing = Object.entries(ACTIONS).flatMap(([action, equivalent]) => {
      if (typeof equivalent === 'string') return [];
      const [command, file] = equivalent;
      const shown = lines(readFileSync(join(SRC, file), 'utf8'), file.endsWith('tsx') ? 'tsx' : 'ts').map(commandOf);
      return shown.includes(command) ? [] : [`${action}: ${file} shows no "${command}" line`];
    });
    expect(missing).toEqual([]);
  });
});
