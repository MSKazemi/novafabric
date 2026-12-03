/// <reference types="vite/client" />
/**
 * How the 3D view draws its labels (troika-three-text, behind drei's `<Text>`).
 *
 * - **Font.** Without one, troika loads a font from a public CDN. The viewer must work
 *   without internet, and its Content-Security-Policy refuses that host anyway, so
 *   every `<Text>` passes {@link LABEL_FONT_URL}: JetBrains Mono (OFL-1.1, the
 *   dashboard's own monospace font), Latin subset, bundled into `/topology/assets/`.
 *   troika reads WOFF, not WOFF2. A character outside that subset is not fetched from
 *   anywhere: `vite.config.ts` points troika's fallback resolver at the viewer's own
 *   origin, which serves nothing, so such a label is not drawn.
 * - **Main thread.** troika's typesetting worker loads its code with
 *   `importScripts(blob:…)`, which the policy's `script-src` (no `blob:`) refuses, so
 *   the labels would never draw. A label appears only on hover or selection, so
 *   typesetting it on the main thread costs nothing noticeable.
 *
 * `troika-three-text` is declared in `package.json` at drei's own range (`^0.52`), so
 * this configures the one copy drei renders with, not a second one.
 */
import { configureTextBuilder } from "troika-three-text";
import labelFontUrl from "@fontsource/jetbrains-mono/files/jetbrains-mono-latin-400-normal.woff?url";

export const LABEL_FONT_URL: string = labelFontUrl;

configureTextBuilder({ useWorker: false });
