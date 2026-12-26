import { flushSync } from "react-dom";

/** Makes a change on screen as one movement: what has the same `view-transition-name` before and after glides to its new place, and
 *  the rest fades. At once in a browser that can't, and for people who asked for less motion. */
export function morph(change: () => void) {
  if (!document.startViewTransition || matchMedia("(prefers-reduced-motion: reduce)").matches) return change();
  document.startViewTransition(() => flushSync(change));
}
