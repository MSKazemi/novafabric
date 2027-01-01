/**
 * Boots a REAL `nova serve` for the live smoke suite.
 *
 * Unlike tests/e2e (which answers /api/** from canned fixtures against the
 * static preview build), this starts the Python server the dashboard actually
 * ships with, over a throwaway NOVAFABRIC_HOME seeded with real capsules.
 *
 * Safety rules, all enforced here:
 *   - the port is asked from the OS (listen on 0) unless a test names one, and a
 *     named port that is already taken fails the start;
 *   - every NOVAFABRIC_* / NOVA_* variable inherited from the shell is dropped
 *     and replaced by paths inside a fresh mkdtemp dir, so the live data tree
 *     can never be read or written;
 *   - the server process, anything it started (its own process group) and the temp
 *     dir are always removed in `stop()`;
 *   - the server's output goes to `logFile` (when given) only after every
 *     `token=` / `ticket=` value and the token itself are redacted: `nova serve`
 *     prints its URLs with the full token even without a TTY.
 *
 * Environment:
 *   NOVA_E2E_PYTHON   interpreter with novafabric installed
 *                     (default: ../../.venv/bin/python, else python3)
 *   NOVA_E2E_REQUIRED "1" turns a skip into a failure (the CI browser-gates job
 *                     sets it, so a missing interpreter cannot pass silently)
 *   NOVA_E2E_OLD_PYTHON  interpreter with an older release, for mixed-version.spec.ts
 *                     (which is skipped without it)
 *   PW_CHANNEL        use an installed browser (e.g. "chrome") instead of
 *                     Playwright's bundled Chromium
 */
import { spawn, spawnSync, type ChildProcess } from 'node:child_process';
import { appendFileSync, existsSync, mkdirSync, mkdtempSync, readdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { createServer } from 'node:net';
import { tmpdir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { chromium, type Page } from '@playwright/test';

export interface LiveServer {
  base: string;
  token: string;
  home: string;
  /** The environment the server and the seeding CLI calls run with (temp paths only). */
  env: NodeJS.ProcessEnv;
  /** End the server process and keep its home, port and token: an outage. */
  halt: () => Promise<void>;
  /** Start it again after `halt()`, at the same address. Fails when the port was taken meanwhile. */
  resume: () => Promise<void>;
  /** End the server for good and remove its home. */
  stop: () => Promise<void>;
}

export interface StartOptions {
  /** Where to write the server's redacted stdout+stderr when it stops (a CI artifact). */
  logFile?: string;
  /**
   * Run `nova seal init` in the throwaway home before seeding, so every seeded
   * capture is sealed (local, self-asserted identity; offline, no TSA).
   */
  seal?: boolean;
  /**
   * Configure one alert webhook on a closed loopback port, for the server and for
   * CLI calls made with `env`: their `ops.*` alerts are then recorded in the
   * throwaway audit log (as failed deliveries) and listed by the alerts feed.
   * Without an endpoint the built-in sources record nothing (ADR-0192 D3).
   */
  alerts?: boolean;
  /**
   * Listen on this port instead of one the OS picks, for a test that needs a
   * particular origin. The start fails when something already listens there, so
   * another server is never tested in this one's place.
   */
  port?: number;
  /** Extra `nova serve` flags (e.g. `--topology`). */
  serveArgs?: string[];
  /** Extra environment for the server, on top of the cleaned one. */
  env?: Record<string, string>;
  /**
   * One entry per seeded capsule: the model that capsule's run called, or `null` for a run
   * that called none. The topology graph links each run to the models it called, so runs
   * that name the same model form one cluster and runs that name different models form
   * separate ones (a run that calls nothing has no edge and lands in the shared "misc"
   * cluster). A recorded call is written into the capsule after the capture, with no
   * network and no provider; it cannot be combined with `seal`, which would no longer
   * cover the capsule. Shorter than `capsules` leaves the rest without a call.
   */
  modelCalls?: Array<string | null>;
  /** The interpreter to run instead of `pythonBin()`: another installed release. */
  python?: string;
  /** How many of the seeded capsules (the last ones) record a failed run. */
  failing?: number;
  /**
   * Fill the throwaway home before anything is captured or served, for a store too
   * large to capture run by run (dashboard-perf.spec.ts).
   */
  prepare?: (seed: { python: string; home: string; env: NodeJS.ProcessEnv }) => void;
}

/** A recorded model call for `model`, in the shape the topology seed reads. */
function modelCallRecord(model: string, n: number): string {
  return `${JSON.stringify({
    model_call_id: `live-e2e-${n}`,
    'gen_ai.system': 'live-e2e',
    'gen_ai.request.model': model,
    'gen_ai.response.model': model,
    status: 'success',
  })}\n`;
}

/** Keep at most this much server output (the tail), so a chatty run stays bounded. */
const LOG_LIMIT_BYTES = 2 * 1024 * 1024;

/**
 * The server output with credentials removed. `nova serve` prints `?ticket=`
 * links on a terminal and no token; the output is redacted all the same: COLUMNS
 * (set on the child) keeps a line whole, and any token left after the regex is
 * replaced too.
 * If the token could still be reassembled from the text (a wrapped line), the
 * log is withheld rather than written.
 */
export function redactServeLog(text: string, token: string): string {
  let out = text.replace(/([?&](?:token|ticket)=)[^\s&#│"']+/g, '$1<redacted>');
  if (token) out = out.split(token).join('<redacted>');
  const squashed = out.replace(/[\s│]+/g, '');
  if (token && squashed.includes(token)) {
    return '[nova serve log withheld: the session token could not be redacted from it]\n';
  }
  return out;
}

/**
 * Before the page's scripts run, store the connection a Connect to this server
 * would leave (once per tab). A dashboard link carries no token.
 */
export async function seedConnection(page: Page, server: LiveServer): Promise<void> {
  await page.addInitScript(([token, base]) => {
    try {
      if (window.location.origin !== base || sessionStorage.getItem('e2e-seeded')) return;
      sessionStorage.setItem('e2e-seeded', '1');
      localStorage.setItem('novafabric.serve-token', token);
      localStorage.setItem('novafabric.serve-base', base);
    } catch {
      // A frame without storage (about:blank) needs no connection.
    }
  }, [server.token, server.base] as const);
}

/** Why the suite cannot run here, or null when it can. */
export function skipReason(): string | null {
  if (!process.env.PW_CHANNEL) {
    let exe = '';
    try {
      exe = chromium.executablePath();
    } catch {
      /* no bundled browser registered */
    }
    if (!exe || !existsSync(exe)) {
      return 'no Playwright browser installed (run `npx playwright install chromium`, or set PW_CHANNEL=chrome)';
    }
  }
  const py = pythonBin();
  const probe = spawnSync(py, ['-m', 'novafabric.cli.main', '--help'], { encoding: 'utf8' });
  if (probe.status !== 0) {
    return `novafabric is not importable by ${py} (set NOVA_E2E_PYTHON)`;
  }
  return null;
}

export function pythonBin(): string {
  if (process.env.NOVA_E2E_PYTHON) return process.env.NOVA_E2E_PYTHON;
  const venv = resolve(dirname(fileURLToPath(import.meta.url)), '../../../../.venv/bin/python');
  return existsSync(venv) ? venv : 'python3';
}

/** A free loopback port: any one, or `wanted` itself (rejects when it is taken). */
function freePort(wanted = 0): Promise<number> {
  return new Promise((resolvePort, reject) => {
    const srv = createServer();
    srv.once('error', reject);
    srv.listen(wanted, '127.0.0.1', () => {
      const addr = srv.address();
      const port = typeof addr === 'object' && addr ? addr.port : 0;
      srv.close(() => resolvePort(port));
    });
  });
}

/** Environment for a child: the shell's, minus anything that could point at real data. */
function cleanEnv(home: string): NodeJS.ProcessEnv {
  const env: NodeJS.ProcessEnv = {};
  for (const [k, v] of Object.entries(process.env)) {
    if (/^(NOVAFABRIC_|NOVA_(?!E2E_))/.test(k) || k === 'FORCE_COLOR' || k === 'COLORTERM') continue;
    env[k] = v;
  }
  env.NOVAFABRIC_HOME = home;
  env.NOVAFABRIC_CAPSULE_DIR = join(home, 'capsules');
  env.NOVAFABRIC_DB_PATH = join(home, 'registry.db');
  // Saved views default to the working directory: without this every server of the
  // run lists the others' views, and they stay in the checkout.
  env.NOVAFABRIC_VIEWS_DIR = join(home, 'views');
  // The audit-log path does not follow NOVAFABRIC_HOME: without this, a local
  // run appends the seeded captures and the server's actions to the developer's
  // real audit log.
  env.NOVAFABRIC_AUDIT_LOG_PATH = join(home, 'audit.jsonl');
  env.NOVAFABRIC_SUGGEST = '0';
  return env;
}

/**
 * Environment for running the CLI as an auditor on another machine would: fresh HOME
 * and XDG_* directories under `root`, a fresh empty NOVAFABRIC_HOME, a private audit
 * log, and no NOVAFABRIC_* / NOVA_* / XDG_* variable from the shell or the server. So
 * the verdict cannot lean on the server's keys, seal config or Merkle log, and nothing
 * is appended to the developer's real audit log.
 */
export function offlineCliEnv(root: string): NodeJS.ProcessEnv {
  const env: NodeJS.ProcessEnv = {};
  for (const [k, v] of Object.entries(process.env)) {
    if (/^(NOVAFABRIC_|NOVA_|XDG_)/.test(k) || k === 'FORCE_COLOR' || k === 'COLORTERM') continue;
    env[k] = v;
  }
  const dirs: Array<[string, string]> = [
    ['HOME', 'home'],
    ['XDG_CONFIG_HOME', 'xdg-config'],
    ['XDG_DATA_HOME', 'xdg-data'],
    ['XDG_CACHE_HOME', 'xdg-cache'],
    ['XDG_STATE_HOME', 'xdg-state'],
    ['NOVAFABRIC_HOME', 'novafabric-home'],
  ];
  for (const [name, sub] of dirs) {
    const dir = join(root, sub);
    mkdirSync(dir, { recursive: true });
    env[name] = dir;
  }
  env.NOVAFABRIC_AUDIT_LOG_PATH = join(root, 'audit.jsonl');
  env.NOVAFABRIC_SUGGEST = '0';
  // Plain text, one line per message: the assertions read the CLI's own words.
  env.NO_COLOR = '1';
  env.COLUMNS = '240';
  return env;
}

/**
 * Kill what is left of the process group the server led. `nova serve --topology`
 * starts worker processes that outlive it.
 */
function reapGroup(pid: number | undefined): void {
  // A negative pid names a group; 0 or 1 would name far more than this server.
  if (!pid || pid <= 1) return;
  try {
    process.kill(-pid, 'SIGKILL');
  } catch {
    /* nothing left in the group */
  }
}

async function waitHealthy(base: string, child: ChildProcess, ms: number): Promise<void> {
  const end = Date.now() + ms;
  while (Date.now() < end) {
    if (child.exitCode !== null) throw new Error(`nova serve exited early (code ${child.exitCode})`);
    try {
      const r = await fetch(`${base}/api/health`);
      if (r.ok) return;
    } catch {
      /* not up yet */
    }
    await new Promise((r) => setTimeout(r, 500));
  }
  throw new Error(`nova serve did not become healthy within ${ms} ms`);
}

export async function startServer(capsules = 2, opts: StartOptions = {}): Promise<LiveServer> {
  const py = opts.python ?? pythonBin();
  const home = mkdtempSync(join(tmpdir(), 'nova-live-e2e-'));
  const env = { ...cleanEnv(home), ...opts.env };
  let child: ChildProcess | null = null;
  let token = '';
  const chunks: Buffer[] = [];
  let logged = 0;
  const keep = (b: Buffer) => {
    chunks.push(b);
    logged += b.length;
    while (logged > LOG_LIMIT_BYTES && chunks.length > 1) logged -= chunks.shift()!.length;
  };
  const writeLog = () => {
    if (!opts.logFile) return;
    // The token file may not exist yet if startup failed; read it if it does.
    const tokenPath = join(home, '.serve-token');
    const tok = token || (existsSync(tokenPath) ? readFileSync(tokenPath, 'utf8').trim() : '');
    mkdirSync(dirname(opts.logFile), { recursive: true });
    writeFileSync(opts.logFile, redactServeLog(Buffer.concat(chunks).toString('utf8'), tok));
  };
  const halt = async () => {
    if (child && child.exitCode === null) {
      child.kill('SIGTERM');
      await new Promise<void>((done) => {
        const t = setTimeout(() => {
          child?.kill('SIGKILL');
          done();
        }, 5000);
        child?.once('exit', () => {
          clearTimeout(t);
          done();
        });
      });
    }
    reapGroup(child?.pid);
    // A pid the system may give to another process: never signalled twice.
    child = null;
  };
  const stop = async () => {
    await halt();
    writeLog();
    rmSync(home, { recursive: true, force: true });
  };
  try {
    opts.prepare?.({ python: py, home, env });
    if (opts.alerts) {
      env.NOVA_ALERTS_WEBHOOK = `http://127.0.0.1:${await freePort()}/alerts`;
      env.NOVA_ALERTS_MAX_RETRIES = '0';
      env.NOVA_ALERTS_TIMEOUT_S = '2';
    }
    const job = join(home, 'job.py');
    writeFileSync(job, 'print("live e2e job")\n');
    const failingJob = join(home, 'failing_job.py');
    writeFileSync(failingJob, 'raise SystemExit(3)\n');
    if (opts.seal) {
      const init = spawnSync(py, ['-m', 'novafabric.cli.main', 'seal', 'init'], {
        env,
        encoding: 'utf8',
        timeout: 120_000,
      });
      if (init.status !== 0) throw new Error(`nova seal init failed: ${init.stdout}\n${init.stderr}`);
    }
    if (opts.seal && opts.modelCalls?.some((m) => m !== null)) {
      throw new Error('modelCalls rewrites a capsule after capture, so it cannot be sealed');
    }
    const capsuleRoot = env.NOVAFABRIC_CAPSULE_DIR!;
    for (let i = 0; i < capsules; i++) {
      const before = new Set(existsSync(capsuleRoot) ? readdirSync(capsuleRoot) : []);
      const fails = i >= capsules - (opts.failing ?? 0);
      const cap = spawnSync(py, ['-m', 'novafabric.cli.main', 'capture', '--', 'python3', fails ? failingJob : job], {
        env,
        encoding: 'utf8',
        timeout: 180_000,
      });
      // `nova capture` exits with the status of the command it ran.
      if (cap.status !== (fails ? 3 : 0)) throw new Error(`seeding capsule failed: ${cap.stdout}\n${cap.stderr}`);
      const model = opts.modelCalls?.[i] ?? null;
      if (model !== null) {
        const made = readdirSync(capsuleRoot).filter((n) => !before.has(n));
        if (made.length !== 1) throw new Error(`expected one new capsule after capture ${i}, found ${made.length}`);
        appendFileSync(join(capsuleRoot, made[0], 'model-calls.jsonl'), modelCallRecord(model, i));
      }
    }
    const port = await freePort(opts.port);
    const serveArgs = ['serve', '--experimental', '--no-browser', ...(opts.serveArgs ?? [])];
    const base = `http://127.0.0.1:${port}`;
    const launch = async () => {
      const started = spawn(
        py,
        ['-m', 'novafabric.cli.main', ...serveArgs, '--port', String(port)],
        // Wide COLUMNS: the startup panel then prints each URL on one line, so the
        // token in it is one string the redaction can find.
        // Its own process group, so `halt()` can also end what it leaves running.
        { env: { ...env, COLUMNS: '240' }, stdio: ['ignore', 'pipe', 'pipe'], detached: true },
      );
      child = started;
      started.stdout?.on('data', keep);
      started.stderr?.on('data', keep);
      await waitHealthy(base, started, 120_000);
    };
    const resume = async () => {
      if (child) throw new Error('resume() without halt(): the server is still running');
      await freePort(port);
      await launch();
    };
    await launch();
    token = readFileSync(join(home, '.serve-token'), 'utf8').trim();
    return { base, token, home, env, halt, resume, stop };
  } catch (e) {
    await stop();
    throw e;
  }
}
