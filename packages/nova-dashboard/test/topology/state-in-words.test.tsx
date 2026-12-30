// @vitest-environment jsdom
/**
 * States of the 3D view are told apart by their words, not by colour or an unnamed mark
 * alone (WCAG 2.2 1.4.1).
 */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it } from "vitest";

import { TimeSlider } from "../../src/components/topology/TimeSlider.js";

let container: HTMLDivElement;
let root: Root;

beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
});

afterEach(() => {
  act(() => root.unmount());
  container.remove();
});

describe("the live badge", () => {
  it.each([
    [true, "LIVE", false],
    [false, "GO LIVE", true],
  ])("when live is %s reads %s", async (isLive, words, isButton) => {
    await act(async () => {
      root.render(
        <TimeSlider
          fineWindows={[]}
          coarseWindows={[]}
          selectedWindowId={null}
          isLive={isLive}
          onWindowSelect={() => {}}
          onLiveModeResume={() => {}}
        />,
      );
    });
    const badge = container.firstElementChild!.firstElementChild!;
    expect(badge.textContent).toBe(words);
    expect(badge.tagName === "BUTTON").toBe(isButton);
  });
});
