/**
 * Review go-collector-ts-packages-08 — the TV-5 WebSocket must carry the serve token.
 * It is the only TV-5 connection that does so in the URL: the REST calls send it as an
 * `Authorization` header (#278, see test/auth/serve-token.test.ts).
 */
import { describe, expect, it } from "vitest";

import { tv5WsUrl } from "../../src/api/endpoints.js";

describe("TV-5 URLs", () => {
  it("builds the WebSocket URL with the token and the page's scheme", () => {
    expect(tv5WsUrl("t", { protocol: "http:", host: "127.0.0.1:4321" })).toBe(
      "ws://127.0.0.1:4321/api/tv5/ws?ticket=t",
    );
    expect(tv5WsUrl("t", { protocol: "https:", host: "h" })).toBe("wss://h/api/tv5/ws?ticket=t");
  });

  it("URL-encodes the token", () => {
    expect(tv5WsUrl("a b&c", { protocol: "http:", host: "h" })).toBe("ws://h/api/tv5/ws?ticket=a%20b%26c");
  });
});
