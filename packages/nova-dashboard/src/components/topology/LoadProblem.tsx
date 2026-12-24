/**
 * What the viewer says when a load failed or brought only a part, with a way to try again.
 * The same rule as the dashboard's Lineage tab: the last good data stays on screen, and
 * the text says that it is the last good data.
 */

export function LoadProblem({
  children,
  busy,
  onRetry,
}: {
  children: React.ReactNode;
  busy: boolean;
  onRetry: () => void;
}): React.ReactElement {
  return (
    <div
      role="alert"
      style={{
        padding: "6px 12px",
        background: "#fef2f2",
        borderBottom: "1px solid #fecaca",
        color: "#991b1b",
        fontSize: 12,
        fontFamily: "monospace",
      }}
    >
      {children}{" "}
      <button type="button" onClick={onRetry} disabled={busy} style={{ fontFamily: "monospace", fontSize: 12 }}>
        {busy ? "Retrying…" : "Retry"}
      </button>
    </div>
  );
}
