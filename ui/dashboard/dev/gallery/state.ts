import type { ReactNode } from 'react';

/** One state of a component, as the gallery shows it. */
export interface GalleryState {
  show: ReactNode;
  /**
   * Height in px of a box that holds a dialog or an open list. The box is `inert`: dialogs that are
   * all open at once would otherwise fight for the focus and the Tab key.
   */
  stage?: number;
  /** What a user does to get here, for a state no prop can set. Runs once the state is on the page. */
  act?: (box: HTMLElement) => void;
  /** Repeats `act` at this interval in ms, for a state that ends by itself. */
  repeatMs?: number;
  /** Takes the whole row. */
  wide?: true;
  /** The component is right to render nothing here. The unit test checks that it does. */
  nothing?: true;
}

export type GalleryStates = Record<string, GalleryState>;

/**
 * One state for each key of `values`. Type `values` as `Record<TheUnion, …>`: a variant added to the
 * component is then a type error here until it has its state.
 */
export function each<K extends string, V>(
  values: Record<K, V>,
  state: (key: K, value: V) => GalleryState,
): GalleryStates {
  return Object.fromEntries((Object.entries(values) as [K, V][]).map(([key, value]) => [key, state(key, value)]));
}

export const noop = (): void => {};

/** Presses the button of the state, or the one that matches `selector`. */
export function press(selector = 'button') {
  return (box: HTMLElement): void => box.querySelector<HTMLElement>(selector)?.click();
}

/** Types into the text field of the state. */
export function type(text: string) {
  return (box: HTMLElement): void => {
    const input = box.querySelector('input');
    if (!input) return;
    // React tracks the value it wrote; only the element's own setter makes the change visible to it.
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')?.set?.call(input, text);
    input.dispatchEvent(new Event('input', { bubbles: true }));
  };
}
