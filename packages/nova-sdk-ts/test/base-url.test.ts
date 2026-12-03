import { describe, expect, it } from "vitest";

import { NovaFabricClient } from "../src/index.js";
import { jsonResponse, recordingFetch } from "./helpers.js";

async function firstRequestUrl(baseUrl: string): Promise<string> {
  const { fetchImpl, requests } = recordingFetch([jsonResponse({ run_id: "r1" })]);
  const client = new NovaFabricClient({ baseUrl, fetch: fetchImpl });
  await client.getCapsule("r1").catch(() => undefined);
  return requests[0]!.url;
}

describe("baseUrl normalisation", () => {
  it("drops every trailing slash and nothing else", async () => {
    expect(await firstRequestUrl("https://nova.example.com/v0")).toBe(
      "https://nova.example.com/v0/capsules/r1",
    );
    expect(await firstRequestUrl("https://nova.example.com/v0///")).toBe(
      "https://nova.example.com/v0/capsules/r1",
    );
  });

  it("handles a long run of slashes that is not at the end in linear time", () => {
    const baseUrl = `https://nova.example.com/${"/".repeat(200_000)}v0`;
    const started = performance.now();
    const client = new NovaFabricClient({ baseUrl, fetch: recordingFetch([]).fetchImpl });
    expect(client).toBeInstanceOf(NovaFabricClient);
    // The old trailing-slash regex took tens of seconds on this input.
    expect(performance.now() - started).toBeLessThan(1_000);
  });
});
