import { describe, expect, it } from "vitest";

import { NovaFabricClient } from "../src/index.js";
import { jsonResponse, recordingFetch } from "./helpers.js";

describe("capsule findings", () => {
  it("types the findings of a capsule with a broken seal, absent otherwise", async () => {
    const summary = { run_id: "run-1", status: "succeeded" };
    const finding = { code: "seal_invalid", message: "seal does not verify" };
    const { fetchImpl } = recordingFetch([
      jsonResponse({ ...summary, seal_invalid: true, findings: [finding] }),
      jsonResponse(summary),
    ]);
    const client = new NovaFabricClient({
      baseUrl: "https://nova.example.com/v0",
      fetch: fetchImpl,
    });

    const broken = await client.getCapsule("run-1");
    expect(broken.data.findings?.[0]?.code).toBe("seal_invalid");
    const sound = await client.getCapsule("run-1");
    expect(sound.data.findings).toBeUndefined();
  });
});
