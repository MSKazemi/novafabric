/**
 * Every shared component in every state, on one page of the dev server. How to open it and how to
 * add to it: docs/developer-guide.md, "Component gallery".
 */
import { useEffect, useRef, useState } from 'react';
import { DialogContainer } from '../../src/components/ui/primitives/Dialog';
import { ASTRO } from './astroStates';
import { installMocks } from './mocks';
import { PRIMITIVES } from './primitives';
import { SHARED } from './shared';
import type { GalleryState, GalleryStates } from './state';

export const GALLERY: Record<string, GalleryStates> = { ...PRIMITIVES, ...SHARED };

/**
 * In every page and script that carries the gallery. The checks that no build holds it look for this
 * text: tests/e2e/component-gallery-not-built.spec.ts, and for the wheel
 * tests/packaging_metadata/test_serve_static_is_dashboard_only.py.
 */
export const GALLERY_MARKER = 'novafabric-component-gallery';

installMocks();

export function State({ name, state }: { name: string; state: GalleryState }) {
  const box = useRef<HTMLDivElement>(null);
  // A dialog of a stage is drawn in its box, which must be on the page first.
  const [stage, setStage] = useState<HTMLDivElement>();
  useEffect(() => { if (state.stage && box.current) setStage(box.current); }, [state.stage]);
  const { act, repeatMs } = state;
  useEffect(() => {
    if (!act || (state.stage && !stage)) return; // a stage's content is not on the page yet
    const run = () => { if (box.current) act(box.current); };
    run();
    if (!repeatMs) return;
    const id = setInterval(run, repeatMs);
    return () => clearInterval(id);
  }, [act, repeatMs, state.stage, stage]);

  return (
    <figure className="gallery-state" data-wide={state.wide}>
      <figcaption>{name}</figcaption>
      <div
        ref={box}
        className={state.stage ? 'gallery-stage' : 'gallery-box'}
        style={{ height: state.stage }}
        inert={Boolean(state.stage || state.act)}
        data-nothing={state.nothing}
      >
        {state.stage ? stage && <DialogContainer.Provider value={stage}>{state.show}</DialogContainer.Provider> : state.show}
      </div>
    </figure>
  );
}

/**
 * Keys and presses stop at <body> unless a dialog that a reader opened is on the page. The dialogs
 * shown in a stage listen on `window` for Tab and Escape, and the open list on `document` for a
 * press outside it; without this they would hold the reader's Tab key and close by themselves.
 */
function useQuietStages(): void {
  useEffect(() => {
    const quiet = (e: Event) => {
      const live = [...document.querySelectorAll('[aria-modal="true"]')].some((d) => !d.closest('[inert]'));
      if (!live) e.stopPropagation();
    };
    document.body.addEventListener('keydown', quiet);
    document.body.addEventListener('mousedown', quiet);
    return () => {
      document.body.removeEventListener('keydown', quiet);
      document.body.removeEventListener('mousedown', quiet);
    };
  }, []);
}

export default function Gallery() {
  useQuietStages();
  // The command palettes scroll their first row into view, and the page with it.
  useEffect(() => {
    const target = document.getElementById(decodeURIComponent(window.location.hash.slice(1)));
    if (target) target.scrollIntoView();
    else window.scrollTo(0, 0);
  }, []);

  return (
    <div data-gallery={GALLERY_MARKER}>
      <nav aria-label="Components" className="gallery-index">
        {[...Object.keys(GALLERY), ...Object.keys(ASTRO)].map((file) => <a key={file} href={`#${file}`}>{file}</a>)}
      </nav>
      {Object.entries(GALLERY).map(([file, states]) => (
        <section key={file} id={file} className="gallery-part" aria-labelledby={`${file}-name`}>
          <h2 id={`${file}-name`}>{file}</h2>
          <div className="gallery-states">
            {Object.entries(states).map(([name, state]) => <State key={name} name={name} state={state} />)}
          </div>
        </section>
      ))}
    </div>
  );
}
