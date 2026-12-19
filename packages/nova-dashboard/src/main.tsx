import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import App from "./App.js";
import { acquireServeToken, signInFromLink } from "./auth/serveToken.js";

const root = document.getElementById("root");
if (!root) throw new Error("Missing #root element");
// A printed link is exchanged for a cookie; a dashboard on another origin hands the
// token over by message. Wait for either first.
void signInFromLink()
  .then((signedIn) => signedIn || acquireServeToken())
  .finally(() => {
    createRoot(root).render(
      <StrictMode>
        <App />
      </StrictMode>,
    );
  });
