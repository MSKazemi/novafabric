/**
 * LazyTV5Panel — the 3D view, whose code is loaded when the view is opened.
 *
 * Three.js is most of the viewer's code and most visits never open the 3D view, so the
 * panel is imported on demand. This file must stay free of static imports of it (types
 * are fine): `test/topology/first-load-chunks.test.ts` reads the build and checks that.
 *
 * `React.lazy` is not used because it keeps a failed import for good; here Retry asks again.
 */
import { useEffect, useRef, useState } from "react";
import { LoadProblem } from "./LoadProblem.js";

export type PanelModule = Pick<typeof import("./TV5Panel.js"), "TV5Panel">;

export const LOADING_3D = "Loading the 3D view…";

const importPanel = (): Promise<PanelModule> => import("./TV5Panel.js");

export function LazyTV5Panel({
  token,
  load = importPanel,
}: {
  token: string;
  /** Replaced in tests. Read when the view opens and on Retry. */
  load?: () => Promise<PanelModule>;
}): React.ReactElement {
  const viewRef = useRef<HTMLDivElement>(null);
  const [panel, setPanel] = useState<PanelModule | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    let left = false;
    load().then(
      (loaded) => {
        if (!left) setPanel(loaded);
      },
      (e: unknown) => {
        if (!left) setProblem(String(e));
      },
    );
    return () => {
      left = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [attempt]);

  const retry = (): void => {
    // The Retry button goes away with the message: without this, keyboard focus is lost.
    viewRef.current?.focus();
    setProblem(null);
    setAttempt((n) => n + 1);
  };

  return (
    <div
      ref={viewRef}
      role="region"
      aria-label="3D view"
      aria-busy={!panel && !problem}
      tabIndex={-1}
      style={{ width: "100%", height: "100%" }}
    >
      {panel ? (
        <panel.TV5Panel token={token} />
      ) : problem ? (
        <LoadProblem busy={false} onRetry={retry}>
          The 3D view could not be loaded ({problem}). The other views still work. If Retry does not
          help, reload the page: the server may have been updated since it was opened.
        </LoadProblem>
      ) : (
        <div role="status" style={{ padding: 24, fontFamily: "monospace", fontSize: 12 }}>
          {LOADING_3D}
        </div>
      )}
    </div>
  );
}
