/** Arrow keys in a grid of buttons with `data-key`: focus moves to the nearest one that way. */
export function moveFocus(e: React.KeyboardEvent<HTMLElement>, box: HTMLElement | null) {
  const dir = { ArrowRight: [1, 0], ArrowLeft: [-1, 0], ArrowDown: [0, 1], ArrowUp: [0, -1] }[e.key];
  if (!dir || !box) return;
  e.preventDefault();
  const from = e.currentTarget, a = from.getBoundingClientRect();
  let best: HTMLElement | null = null, least = Infinity;
  for (const el of box.querySelectorAll<HTMLElement>("[data-key]")) {
    const b = el.getBoundingClientRect(), x = b.left - a.left, y = b.top - a.top;
    const along = x * dir[0] + y * dir[1], across = Math.abs(x * dir[1]) + Math.abs(y * dir[0]);
    if (el !== from && along > 4 && along + across * 4 < least) { least = along + across * 4; best = el; }
  }
  best?.focus();
}
