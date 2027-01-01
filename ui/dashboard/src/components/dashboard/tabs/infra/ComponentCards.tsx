// Static component-status cards for the Infra tab. Extracted verbatim from
// InfraTab.tsx (dashboard-modernization split).
import { BADGE_COLOR, BADGE_LABEL, CmdBadge, type StatusBadge } from './badges';

export interface ComponentCard {
  title: string;
  phase: string;
  badge: StatusBadge;
  description: string;
  /** ROADMAP.md and README.md label: works today, experimental, planned or future design. */
  maturity: string;
  features: string[];
  dashboardUi: string | null;
  cliCommands: string[];
  note?: string;
}

export const COMPONENTS: ComponentCard[] = [
  {
    title: 'Run Capsule + Capture',
    phase: 'v0.2',
    badge: 'partial',
    maturity: 'Works today (runners and proxies experimental)',
    description: 'Core capture pipeline — wraps any Python command and records model calls, tool calls, trace events, environment snapshot, and exit code as a portable Run Capsule.',
    features: [
      'nova capture (local, Docker, Kubernetes, Slurm runners)',
      'nova mcp-proxy — MCP stdio wire-level capture',
      'nova api-proxy — non-Python LLM client capture (HTTP proxy)',
      'Model calls and spans follow the OTel GenAI semconv',
      'aiohttp, urllib3 and Bedrock wire-level hooks',
      'sitecustomize injection for Slurm compute nodes',
    ],
    dashboardUi: 'Capture tab (Layer C deferred) — captures appear in Runs tab after running from CLI. Docker runner options (image, network, workdir, user) are configurable in Commands tab → nova capture.',
    cliCommands: ['nova capture', 'nova capture --runner docker', 'nova mcp-proxy', 'nova api-proxy', 'nova new-run-id'],
  },
  {
    title: 'Parent / Child Capsules',
    phase: 'Phase 3 — v0.12',
    badge: 'ui',
    maturity: 'Experimental',
    description: 'Capsule hierarchy for distributed runs: one PARENT per job, one WORKER per rank. A prototype writer your code calls builds it; nova capture does not (ADR-0044–0046).',
    features: [
      'nova run show --with-children — view full hierarchy',
      'nova run validate-distributed — schema + lifecycle validation',
      'nova run lineage --edge-types — typed edge lineage query',
      'PARTIALLY_COMPLETE state for straggler workers',
    ],
    dashboardUi: 'Runs tab — load the parent/child tree for a run ID.',
    cliCommands: ['nova run show', 'nova run validate-distributed'],
  },
  {
    title: 'NovaSeal Cryptographic Core',
    phase: 'Phase 0 — v0.12',
    badge: 'ui',
    maturity: 'Experimental',
    description: 'Opt-in capsule signing — DSSE envelope (ECDSA P-256), RFC 3161 timestamp adapter, SQLite Merkle log, config auto-discovery (ADR-0041).',
    features: [
      'nova verify — verify DSSE signature + RFC 3161 timestamp + Merkle log inclusion',
      'Opt-in seal at the end of nova capture',
    ],
    dashboardUi: 'Evidence tab — verify button on bundles. nova verify is also in the Commands tab.',
    cliCommands: ['nova verify', 'nova export-evidence'],
  },
  {
    title: 'Metadata DB (Postgres)',
    phase: 'Phase 5 — v0.12',
    badge: 'partial',
    maturity: 'Experimental',
    description: 'MetadataStore with Postgres row-level security per tenant, pgBouncer support and dual-track Alembic migrations (ADR-0050–0052).',
    features: [
      'MetadataStore ABC + SQLiteMetadataStore (dev) + PostgresMetadataStore (SET LOCAL RLS)',
      'nova db migrate-to-postgres — SQLite → Postgres row migration',
      'nova db upgrade — run Alembic schema upgrades',
    ],
    dashboardUi: 'The Storage tab can run rebuild-metadata-db; the nova db commands are CLI only.',
    cliCommands: ['nova db migrate-to-postgres'],
    note: 'The server does not add a row to this index today.',
  },
  {
    title: 'Lineage at Scale (KuzuDB / Federation)',
    phase: 'Phase 6 — v0.12',
    badge: 'partial',
    maturity: 'Experimental',
    description: 'Multi-backend lineage store (SQLite → Postgres → KuzuDB → AGE/JanusGraph) with shard federation and OpenLineage emission (ADR-0053). Cross-site reference token verification is future design: it refuses every token.',
    features: [
      'SQLite, KuzuDB, Postgres, Apache AGE and JanusGraph backends',
      'nova lineage-store migrate — migration between backends',
      'Federation layer: shard_query, coordinator, summary',
      'nova lineage emit-openlineage — OpenLineage events',
    ],
    dashboardUi: 'Lineage tab — edge browser with provenance, blast-radius, replay-chain and time-travel queries.',
    cliCommands: ['nova lineage provenance', 'nova lineage blast-radius', 'nova lineage replay-chain', 'nova lineage time-travel', 'nova lineage emit-openlineage'],
  },
  {
    title: 'Server Mode (Postgres, OIDC, RBAC)',
    phase: 'v0.7',
    badge: 'partial',
    maturity: 'Experimental',
    description: 'Multi-user server mode — Postgres backend, REST API, OIDC Device Auth, RBAC with offline tokens (ADR-0018).',
    features: [
      'nova serve --experimental — starts dashboard (this UI)',
      'nova login / nova logout — OIDC device auth',
      'nova server start — server mode daemon',
      'nova server issue-token / revoke-token / assign-role / flush-jwks-cache',
      'REST API + token verification',
    ],
    dashboardUi: 'Runs on nova serve. The Admin tab issues and revokes local session tokens and assigns roles.',
    cliCommands: ['nova serve', 'nova login', 'nova server start'],
    note: 'Launching captures from the browser is deferred pending security review.',
  },
  {
    title: 'Policy + Approval Gates',
    phase: 'v0.8',
    badge: 'ui',
    maturity: 'Works today (WORM adapters experimental)',
    description: 'OPA/Rego policy engine for eval-gated promotion and maker-checker approvals (ADR-0031). Audit log.',
    features: [
      'nova policy test — interactive policy tester',
      'nova policy explain — decision trace',
      'nova approve — record sign-off',
      'nova promote — eval-gated lifecycle transitions',
      'nova hold create / release / list — legal holds',
      'regression_gate.rego — bundled reference policy',
    ],
    dashboardUi: 'Policy tab (interactive tester), Holds tab (create/release), Registry tab (promote + eval).',
    cliCommands: ['nova policy test', 'nova policy explain', 'nova approve', 'nova promote', 'nova rollback'],
  },
  {
    title: 'Standard Eval Suites',
    phase: 'v0.9',
    badge: 'ui',
    maturity: 'Works today',
    description: 'Adapters for GAIA L1, SWE-bench Lite, AgentBench OS, MMLU, TruthfulQA and a smoke suite. Only smoke runs as installed: for the others no image is published, so you supply one (ADR-0033, ADR-0308).',
    features: [
      'nova eval run — run a suite against a registered asset',
      'EvalSuiteAdapter protocol + plugin entry-point loader',
      'novafabric-smoke-v1 (host-env, no container)',
      'gaia-l1, swe-bench-lite, agentbench-os, mmlu-v1, truthfulqa-v1: your image, pinned by digest',
      'Statistical significance testing for regression detection',
    ],
    dashboardUi: 'Registry tab — run eval + Eval Trend sparkline + history chart. See also: Commands tab → nova eval run.',
    cliCommands: ['nova eval run'],
  },
];

export function Card({ c }: { c: ComponentCard }) {
  return (
    <div className="rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-raised)] p-4 space-y-3">
      <div className="flex items-start justify-between gap-3">
        <div>
          <div className="flex items-center gap-2 flex-wrap">
            <h3 className="text-sm font-semibold text-[var(--color-text)]">{c.title}</h3>
            <span className={`text-2xs uppercase tracking-wider px-1.5 py-0.5 rounded border font-medium ${BADGE_COLOR[c.badge]}`}>
              {BADGE_LABEL[c.badge]}
            </span>
          </div>
          <div className="text-[10px] text-[var(--color-text-faint)] mt-0.5 font-mono">{c.phase}</div>
        </div>
      </div>

      <p className="text-xs text-[var(--color-text-muted)] leading-relaxed">{c.description}</p>

      <div>
        <div className="text-[10px] font-medium uppercase tracking-wider text-[var(--color-text-faint)] mb-1.5">{c.maturity}</div>
        <ul className="space-y-0.5">
          {c.features.map((s, i) => (
            <li key={i} className="flex items-start gap-1.5 text-[11px] text-[var(--color-text-muted)]">
              <span aria-hidden="true" className="shrink-0 mt-px text-[var(--color-text-faint)]">•</span>
              {s}
            </li>
          ))}
        </ul>
      </div>

      <div className="rounded border border-[var(--color-border)] bg-[var(--color-bg-sunken)] px-3 py-2 text-[11px] leading-relaxed">
        <span className="font-medium text-[var(--color-text)]">Dashboard: </span>
        {c.dashboardUi ? (
          <span className="text-[var(--color-text-muted)]">{c.dashboardUi}</span>
        ) : (
          <span className="text-[var(--color-status-pending)]">No dashboard UI yet — CLI only.</span>
        )}
      </div>

      {c.cliCommands.length > 0 && (
        <div className="flex flex-wrap gap-1.5 items-center">
          <span className="text-[10px] text-[var(--color-text-faint)]">CLI:</span>
          {c.cliCommands.map((cmd) => <CmdBadge key={cmd} cmd={cmd} />)}
        </div>
      )}

      {c.note && (
        <p className="text-[11px] text-[var(--color-text-faint)] italic leading-relaxed border-l-2 border-[var(--color-border)] pl-2">
          {c.note}
        </p>
      )}
    </div>
  );
}
