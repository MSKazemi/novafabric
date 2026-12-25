/**
 * What stands in for the server and the clipboard on the gallery page: it needs no `nova serve`,
 * sends nothing to one and never writes to the reader's clipboard.
 */
import { api, type RunSummary, type ServerVersionInfo } from '../../src/lib/api';
import { CAPABILITY_LABELS, DASHBOARD_API_CONTRACT } from '../../src/lib/versionContract';

/** The clipboard refuses a text that starts with this, as a browser without permission does. */
export const REFUSED_COPY = 'refused: ';

/** Left out of the server's list: one it does not serve, one that needs a `nova serve` flag. */
export const NOT_SERVED = 'cost_analysis';
export const NOT_ENABLED = 'topology';

const VERSION: ServerVersionInfo = {
  service: 'nova-serve',
  version: '0.1.0',
  build_sha: 'unknown',
  api_contract: DASHBOARD_API_CONTRACT,
  capabilities: Object.keys(CAPABILITY_LABELS).filter((c) => c !== NOT_SERVED && c !== NOT_ENABLED),
  flag_dependent: [NOT_ENABLED],
};

export function installMocks(): void {
  // The only call a shared component makes. Replaced here, not at `fetch`: a request needs a saved
  // connection, and saving one would replace the reader's own.
  api.serverVersion = async () => VERSION;
  Object.defineProperty(navigator, 'clipboard', {
    configurable: true,
    value: {
      writeText: async (text: string) => {
        if (text.startsWith(REFUSED_COPY)) throw new Error('Clipboard refused');
      },
    },
  });
}

export function mockRun(over: Partial<RunSummary> = {}): RunSummary {
  return {
    run_id: 'run-20260102-090000-0001',
    status: 'success',
    created_at: '2026-01-02T09:00:00Z',
    finished_at: '2026-01-02T09:00:04Z',
    duration_ms: 4200,
    exit_code: 0,
    model_call_count: 3,
    tool_call_count: 2,
    mutating_tool_count: 0,
    command: ['python', 'examples/support_agent/run.py'],
    novafabric_version: '0.1.0',
    capsule_path: 'capsules/run-20260102-090000-0001',
    ...over,
  };
}
