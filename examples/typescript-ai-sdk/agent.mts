// A synthetic TypeScript agent (Vercel AI SDK) that run.py checks NovaFabric against.
//
//   node agent.mts off|on
//
// The model is a scripted server inside this process. No key, provider account or real
// data is used, and a connection to anything but loopback is refused. With `on`, the AI
// SDK's OpenTelemetry spans go to NOVA_OTLP_URL with NOVA_OTLP_TOKEN as bearer token.
//
// The last line of stdout is JSON: what really happened, counted here and never read
// from the telemetry. Nothing in this file depends on NovaFabric.

import http from "node:http";
import net from "node:net";
import type { AddressInfo } from "node:net";
import { performance } from "node:perf_hooks";

import { createOpenAICompatible } from "@ai-sdk/openai-compatible";
import { OpenTelemetry } from "@ai-sdk/otel";
import { OTLPTraceExporter } from "@opentelemetry/exporter-trace-otlp-http";
import { BatchSpanProcessor, NodeTracerProvider } from "@opentelemetry/sdk-trace-node";
import { generateText, stepCountIs, streamText, tool } from "ai";
import { z } from "zod";

const mode = process.argv[2];
if (mode !== "off" && mode !== "on") throw new Error("usage: node agent.mts off|on");

// ── refuse every connection that is not loopback ────────────────────────────
const refused: string[] = [];
const connect = net.Socket.prototype.connect as (...args: any[]) => net.Socket;
net.Socket.prototype.connect = function (this: net.Socket, ...args: any[]) {
  const first = Array.isArray(args[0]) ? args[0][0] : args[0];
  const host = typeof first === "object" ? (first.host ?? "localhost") : (args[1] ?? "localhost");
  if (!["127.0.0.1", "localhost", "::1"].includes(host)) {
    refused.push(String(host));
    throw new Error(`refused a connection to ${host}`);
  }
  return connect.apply(this, args);
} as typeof net.Socket.prototype.connect;
await fetch("http://192.0.2.1/").catch(() => {});
if (refused.length !== 1) throw new Error("the loopback guard is not in effect");
refused.length = 0;

// ── the scripted model ──────────────────────────────────────────────────────
let modelRequests = 0;
let toolBodiesRun = 0;

const completion = (message: object, finishReason: string) => ({
  id: `chatcmpl-stub-${modelRequests}`,
  object: "chat.completion",
  created: 1700000000,
  model: "stub-model",
  choices: [{ index: 0, message, finish_reason: finishReason }],
  usage: { prompt_tokens: 11, completion_tokens: 7, total_tokens: 18 },
});

const server = http.createServer((request, response) => {
  let body = "";
  request.on("data", (chunk) => (body += chunk));
  request.on("end", () => {
    modelRequests += 1;
    const asked = JSON.parse(body);
    if (asked.stream) {
      // One text chunk, then the connection drops: no finish reason, no usage.
      response.writeHead(200, { "content-type": "text/event-stream" });
      const chunk = {
        id: "chatcmpl-stub-stream",
        object: "chat.completion.chunk",
        created: 1700000000,
        model: "stub-model",
        choices: [{ index: 0, delta: { content: "CANARY-PARTIAL" }, finish_reason: null }],
      };
      response.write(`data: ${JSON.stringify(chunk)}\n\n`);
      setTimeout(() => response.destroy(), 50);
      return;
    }
    const toolAnswered = asked.messages.some((m: { role: string }) => m.role === "tool");
    const call = {
      id: "call_stub_1",
      type: "function",
      function: { name: "lookup_order", arguments: '{"order_id":"CANARY-ARG"}' },
    };
    const reply = toolAnswered
      ? completion({ role: "assistant", content: "CANARY-ANSWER" }, "stop")
      : completion({ role: "assistant", content: null, tool_calls: [call] }, "tool_calls");
    response.writeHead(200, { "content-type": "application/json" });
    response.end(JSON.stringify(reply));
  });
});
await new Promise<void>((done) => server.listen(0, "127.0.0.1", done));

const model = createOpenAICompatible({
  name: "stub",
  baseURL: `http://127.0.0.1:${(server.address() as AddressInfo).port}/v1`,
  apiKey: "unused",
}).chatModel("stub-model");

// ── the agent ───────────────────────────────────────────────────────────────
const asked = {
  model,
  instructions: "CANARY-SYSTEM",
  prompt: "Where is my order? CANARY-PROMPT",
  maxRetries: 0,
};

async function toolTurn(telemetry: any, fail: boolean): Promise<string> {
  const lookupOrder = tool({
    description: "Look up one order",
    inputSchema: z.object({ order_id: z.string() }),
    execute: async () => {
      toolBodiesRun += 1;
      if (fail) throw new Error("CANARY-ERROR");
      return { status: "CANARY-RESULT" };
    },
  });
  const { text } = await generateText({
    ...asked,
    tools: { lookup_order: lookupOrder },
    stopWhen: stepCountIs(4),
    telemetry,
  });
  return text;
}

async function cutStream(telemetry: any): Promise<string> {
  const result = streamText({ ...asked, telemetry, onError: () => {} });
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
  if (!failed) throw new Error("the cut stream did not fail");
  return text;
}

const scenarios: [string, (telemetry: any) => Promise<string>, string][] = [
  ["tool-turn", (t) => toolTurn(t, false), "CANARY-ANSWER"],
  ["tool-error", (t) => toolTurn(t, true), "CANARY-ANSWER"],
  ["cut-stream", cutStream, "CANARY-PARTIAL"],
];

const ledger: Record<string, unknown>[] = [];
const started = performance.now();
for (const [name, run, expected] of scenarios) {
  const before = { modelRequests, toolBodiesRun };
  // One provider per scenario, so that each one is one export and one capsule.
  const provider =
    mode === "on"
      ? new NodeTracerProvider({
          spanProcessors: [
            new BatchSpanProcessor(
              new OTLPTraceExporter({
                url: process.env.NOVA_OTLP_URL,
                headers: { Authorization: `Bearer ${process.env.NOVA_OTLP_TOKEN}` },
              }),
              { scheduledDelayMillis: 600000 },
            ),
          ],
        })
      : undefined;
  const text = await run(
    provider
      ? { integrations: new OpenTelemetry({ tracer: provider.getTracer("nova-example") }) }
      : { isEnabled: false },
  );
  // Without this a short script can exit before its spans are sent.
  await provider?.forceFlush();
  await provider?.shutdown();
  if (text !== expected) throw new Error(`${name}: the caller got ${JSON.stringify(text)}`);
  ledger.push({
    name,
    model_requests: modelRequests - before.modelRequests,
    tool_bodies_run: toolBodiesRun - before.toolBodiesRun,
  });
}
const wallMs = Math.round(performance.now() - started);
server.close();

console.log(
  JSON.stringify({
    node: process.versions.node,
    telemetry: mode,
    scenarios: ledger,
    refused_connections: refused,
    wall_ms: wallMs,
    max_rss_kib: process.resourceUsage().maxRSS,
  }),
);
