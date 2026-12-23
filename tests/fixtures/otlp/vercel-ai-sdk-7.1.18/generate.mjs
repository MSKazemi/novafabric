// Regenerate the Vercel AI SDK 7.1.18 capture fixture (synthetic data only).
//
// Nothing here is a NovaFabric dependency and no test runs it: pytest only reads
// the committed files. The model is a scripted loopback server, the collector is
// another, and no key or provider account is used. From the repository root, with
// Node 24:
//
//   REPO=$PWD; FIX=$REPO/tests/fixtures/otlp/vercel-ai-sdk-7.1.18; WORK=$(mktemp -d)
//   (cd $REPO/packages/nova-sdk-ts && npm ci && npm run build)
//   cp $FIX/generate.mjs $WORK/ && cd $WORK && npm init -y >/dev/null
//   npm install --save-exact --ignore-scripts ai@7.1.18 @ai-sdk/openai-compatible@3.0.111 \
//     @ai-sdk/otel@1.0.209 @opentelemetry/api@1.9.1 \
//     @opentelemetry/exporter-trace-otlp-http@0.223.3 \
//     @opentelemetry/sdk-trace-node@2.12.0 zod@4.6.7
//   node generate.mjs $FIX $REPO/packages/nova-sdk-ts/dist/index.js
//
// MANIFEST.json records every package npm resolved, with its integrity hash, and
// the digest of each file written. Span ids and times differ on every run.
//
// What happened is counted here (model requests, tool bodies that ran, what the
// caller got), never by the telemetry, and written to ledger.json.

import { createHash } from "node:crypto";
import { readFileSync, writeFileSync } from "node:fs";
import http from "node:http";
import net from "node:net";
import { join, resolve } from "node:path";
import { performance } from "node:perf_hooks";
import { pathToFileURL } from "node:url";

import { createOpenAICompatible } from "@ai-sdk/openai-compatible";
import { LegacyOpenTelemetry, OpenTelemetry } from "@ai-sdk/otel";
import { OTLPTraceExporter } from "@opentelemetry/exporter-trace-otlp-http";
import { BatchSpanProcessor, NodeTracerProvider } from "@opentelemetry/sdk-trace-node";
import { generateText, stepCountIs, streamText, tool } from "ai";
import { z } from "zod";

// Stack frames would put this machine's paths into the recorded error events.
Error.stackTraceLimit = 0;
for (const name of Object.keys(process.env)) {
  if (name.startsWith("OTEL_")) delete process.env[name];
}

// ── refuse every connection that is not loopback ────────────────────────────
const refused = [];
const connect = net.Socket.prototype.connect;
net.Socket.prototype.connect = function (...args) {
  const first = Array.isArray(args[0]) ? args[0][0] : args[0];
  const host = typeof first === "object" ? (first.host ?? "localhost") : (args[1] ?? "localhost");
  if (!["127.0.0.1", "localhost", "::1"].includes(host)) {
    refused.push(host);
    throw new Error(`refused a connection to ${host}`);
  }
  return connect.apply(this, args);
};
await fetch("http://192.0.2.1/").catch(() => {});
if (refused.length !== 1) throw new Error("the loopback guard is not in effect");
refused.length = 0;

const [outDir, sdkEntry] = process.argv.slice(2);
if (!sdkEntry) throw new Error("usage: node generate.mjs <out dir> <@novafabric/sdk entry>");
const { NovaFabricClient } = await import(pathToFileURL(resolve(sdkEntry)).href);

// ── loopback model and collector ────────────────────────────────────────────
let modelRequests = 0;

function completion(message, finishReason) {
  return {
    id: `chatcmpl-stub-${modelRequests}`,
    object: "chat.completion",
    created: 1700000000,
    model: "stub-model",
    choices: [{ index: 0, message, finish_reason: finishReason }],
    usage: { prompt_tokens: 11, completion_tokens: 7, total_tokens: 18 },
  };
}

const model = http.createServer((request, response) => {
  let body = "";
  request.on("data", (chunk) => (body += chunk));
  request.on("end", () => {
    modelRequests += 1;
    const asked = JSON.parse(body);
    if (asked.stream) {
      // Two text chunks, then the connection drops: no finish reason, no usage.
      response.writeHead(200, { "content-type": "text/event-stream" });
      for (const text of ["CANARY-PARTIAL", " and then"]) {
        response.write(
          `data: ${JSON.stringify({
            id: "chatcmpl-stub-stream",
            object: "chat.completion.chunk",
            created: 1700000000,
            model: "stub-model",
            choices: [{ index: 0, delta: { content: text }, finish_reason: null }],
          })}\n\n`,
        );
      }
      setTimeout(() => response.destroy(), 50);
      return;
    }
    const afterTool = asked.messages.some((m) => m.role === "tool");
    const reply = afterTool
      ? completion({ role: "assistant", content: "CANARY-ANSWER" }, "stop")
      : completion(
          {
            role: "assistant",
            content: null,
            tool_calls: [
              {
                id: "call_stub_1",
                type: "function",
                function: { name: "lookup_order", arguments: '{"order_id":"CANARY-ARG"}' },
              },
            ],
          },
          "tool_calls",
        );
    response.writeHead(200, { "content-type": "application/json" });
    response.end(JSON.stringify(reply));
  });
});

const TOKEN = "loopback-token";
const exports = [];
const collector = http.createServer((request, response) => {
  const chunks = [];
  request.on("data", (chunk) => chunks.push(chunk));
  request.on("end", () => {
    const authorized = request.headers.authorization === `Bearer ${TOKEN}`;
    if (request.url !== "/api/otlp/v1/traces" || !authorized) {
      response.writeHead(403).end();
      return;
    }
    exports.push(Buffer.concat(chunks));
    response.writeHead(200, { "content-type": "application/json" });
    response.end("{}");
  });
});

const listen = (server) =>
  new Promise((done) => server.listen(0, "127.0.0.1", () => done(server.address().port)));
const modelPort = await listen(model);
const collectorPort = await listen(collector);

// The existing SDK supplies the exporter's URL and headers; it sends nothing.
const client = new NovaFabricClient({
  baseUrl: `http://127.0.0.1:${collectorPort}/v0`,
  token: TOKEN,
});
const endpoint = await client.otlpTraceEndpoint();

const stub = createOpenAICompatible({
  name: "stub",
  baseURL: `http://127.0.0.1:${modelPort}/v1`,
  apiKey: "unused",
});

// ── the workflow ────────────────────────────────────────────────────────────
let toolBodiesRun = 0;

const tools = (fail) => ({
  lookup_order: tool({
    description: "Look up one order",
    inputSchema: z.object({ order_id: z.string() }),
    execute: async () => {
      toolBodiesRun += 1;
      if (fail) throw new Error("CANARY-ERROR");
      return { status: "CANARY-RESULT" };
    },
  }),
});

const prompt = {
  instructions: "CANARY-SYSTEM",
  prompt: "Where is my order? CANARY-PROMPT",
  maxRetries: 0,
};

const toolTurn = (telemetry, fail = false) =>
  generateText({
    ...prompt,
    model: stub.chatModel("stub-model"),
    tools: tools(fail),
    stopWhen: stepCountIs(4),
    telemetry,
  });

async function cutStream(telemetry) {
  const result = streamText({
    ...prompt,
    model: stub.chatModel("stub-model"),
    telemetry,
    onError: () => {},
  });
  let text = "";
  let failed = false;
  try {
    for await (const part of result.fullStream) {
      if (part.type === "text-delta") text += part.text;
      if (part.type === "error") failed = true;
    }
  } catch {
    failed = true;
  }
  if (!text.startsWith("CANARY-PARTIAL")) throw new Error("no partial text reached the caller");
  return { text, failed };
}

async function record(name, integration, run, settings = {}) {
  const provider = new NodeTracerProvider({
    spanProcessors: [
      new BatchSpanProcessor(new OTLPTraceExporter(endpoint), { scheduledDelayMillis: 600000 }),
    ],
  });
  const telemetry = {
    ...settings,
    integrations: new integration({ tracer: provider.getTracer("nova-fixture") }),
  };
  const before = { modelRequests, toolBodiesRun, exports: exports.length };
  const result = await run(telemetry);
  await provider.forceFlush();
  await provider.shutdown();
  const sent = exports.slice(before.exports);
  if (sent.length !== 1) throw new Error(`${name}: expected one export, got ${sent.length}`);
  const file = `${name}.json`;
  writeFileSync(join(outDir, file), `${JSON.stringify(JSON.parse(sent[0]), null, 1)}\n`);
  return {
    file,
    model_requests: modelRequests - before.modelRequests,
    tool_bodies_run: toolBodiesRun - before.toolBodiesRun,
    export_requests: sent.length,
    export_bytes: sent[0].length,
    caller_saw: "failed" in result ? (result.failed ? "stream error" : "ok") : "ok",
  };
}

const scenarios = {
  "tool-turn": await record("tool-turn", OpenTelemetry, (t) => toolTurn(t)),
  "tool-error": await record("tool-error", OpenTelemetry, (t) => toolTurn(t, true)),
  "cut-stream": await record("cut-stream", OpenTelemetry, cutStream),
  "inputs-off": await record("inputs-off", OpenTelemetry, (t) => toolTurn(t), {
    recordInputs: false,
    recordOutputs: false,
  }),
  "legacy-telemetry": await record("legacy-telemetry", LegacyOpenTelemetry, (t) => toolTurn(t)),
};

// ── paired wall clock: the same tool turn with telemetry off and on ─────────
const PAIRS = 40;
const WARMUP = 10;
const overheadProvider = new NodeTracerProvider({
  spanProcessors: [new BatchSpanProcessor(new OTLPTraceExporter(endpoint))],
});
const on = {
  integrations: new OpenTelemetry({ tracer: overheadProvider.getTracer("nova-fixture") }),
};
const off = { isEnabled: false };
const timings = { off: [], on: [] };
for (let i = 0; i < WARMUP + PAIRS; i += 1) {
  const order = i % 2 ? ["on", "off"] : ["off", "on"];
  for (const arm of order) {
    const start = performance.now();
    await toolTurn(arm === "on" ? on : off);
    if (arm === "on") await overheadProvider.forceFlush();
    if (i >= WARMUP) timings[arm].push(performance.now() - start);
  }
}
await overheadProvider.shutdown();
const median = (values) => {
  const sorted = [...values].sort((a, b) => a - b);
  return Math.round(((sorted[PAIRS / 2 - 1] + sorted[PAIRS / 2]) / 2) * 100) / 100;
};

model.close();
collector.close();
if (refused.length) throw new Error(`connections left loopback: ${refused}`);

writeFileSync(
  join(outDir, "ledger.json"),
  `${JSON.stringify({ non_loopback_connections: refused.length, scenarios }, null, 1)}\n`,
);

const lock = JSON.parse(readFileSync("package-lock.json", "utf8"));
const installed = Object.entries(lock.packages)
  .filter(([path]) => path)
  .map(([path, entry]) => [path.replace(/^node_modules\//, ""), entry]);
const digest = (file) =>
  `sha256:${createHash("sha256").update(readFileSync(join(outDir, file))).digest("hex")}`;
const files = [...Object.values(scenarios).map((s) => s.file), "ledger.json"];
writeFileSync(
  join(outDir, "MANIFEST.json"),
  `${JSON.stringify(
    {
      node: process.versions.node,
      direct: Object.fromEntries(
        Object.entries(lock.packages[""].dependencies).sort(([a], [b]) => a.localeCompare(b)),
      ),
      resolved: Object.fromEntries(
        installed.map(([name, e]) => [name, `${e.version} ${e.integrity}`]),
      ),
      sha256: Object.fromEntries(files.sort().map((f) => [f, digest(f)])),
      wall_clock_ms: {
        pairs: PAIRS,
        telemetry_off_median: median(timings.off),
        telemetry_on_and_flushed_median: median(timings.on),
        note: "one machine, loopback stub model and collector; not a benchmark",
      },
    },
    null,
    1,
  )}\n`,
);
console.log(JSON.stringify(scenarios, null, 1));
console.log("median ms off/on:", median(timings.off), median(timings.on));
