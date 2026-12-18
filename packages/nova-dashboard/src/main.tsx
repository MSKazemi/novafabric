import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import App from "./App.js";
import { acquireServeToken } from "./auth/serveToken.js";

const root = document.getElementById("root");
if (!root) throw new Error("Missing #root element");
// A dashboard on another origin hands the token over by message: wait for it first.
void acquireServeToken().finally(() => {
  createRoot(root).render(
    <StrictMode>
      <App />
    </StrictMode>,
  );
});
