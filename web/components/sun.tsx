import { useEffect, useId, useRef } from "react";

export type Mood = "waiting" | "thinking" | "happy" | "asking";

const eye = (cx: number, cy: number) => <ellipse key={cx} className="sun-eye" cx={cx} cy={cy} rx="1.05" ry="1.5" />;

/** The trip assistant's mascot: the sun in the logo's airplane window, with eyes. Decoration only, so what it shows is also in words.
 *  `rising`: comes up as it appears. */
export function Sun({ size, mood = "waiting", rising = false }: { size: number; mood?: Mood; rising?: boolean }) {
  const id = useId();
  const sun = useRef<SVGSVGElement>(null);
  // While it waits, its eyes follow the mouse. A touch screen has none, and reduced motion keeps them still.
  useEffect(() => {
    if (mood !== "waiting" || !matchMedia("(hover: hover) and (pointer: fine) and (prefers-reduced-motion: no-preference)").matches) return;
    let frame = 0;
    const look = (x: number, y: number) => {
      sun.current?.style.setProperty("--look-x", `${x.toFixed(2)}px`);
      sun.current?.style.setProperty("--look-y", `${y.toFixed(2)}px`);
    };
    const follow = (e: PointerEvent) => {
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(() => {
        const box = sun.current?.getBoundingClientRect();
        if (!box?.width) return;  // not on screen
        const x = e.clientX - box.x - box.width / 2, y = e.clientY - box.y - box.height / 2;
        const far = Math.max(Math.hypot(x, y), 40);  // close by, they move less
        look((x / far) * 1.6, (y / far) * 1.2);
      });
    };
    const ahead = () => { cancelAnimationFrame(frame); look(0, 0); };
    addEventListener("pointermove", follow, { passive: true });
    document.documentElement.addEventListener("pointerleave", ahead);
    return () => { ahead(); removeEventListener("pointermove", follow); document.documentElement.removeEventListener("pointerleave", ahead); };
  }, [mood]);
  return (
    <svg ref={sun} className={`sun ${rising ? "rising" : ""}`} data-mood={mood} width={size} height={size} viewBox="0 0 32 32" aria-hidden>
      <clipPath id={id}><rect x="8.2" y="4.2" width="15.6" height="23.6" rx="6.8" /></clipPath>
      <g clipPath={`url(#${id})`}><g className="sun-rise"><g className="sun-body">
        <path fill="var(--accent)" d="M8.8 20a7.2 7.2 0 0 1 14.4 0v16H8.8z" />
        <g className="sun-look" fill="var(--on-accent)">
          {mood === "happy" ? <path d="M12 18.4q1.4-2 2.8 0M17.2 18.4q1.4-2 2.8 0" fill="none" stroke="var(--on-accent)" strokeWidth="1.1" strokeLinecap="round" />
            : mood === "asking" ? [eye(14.4, 17), eye(19.4, 16.4)] : [eye(13.4, 18), eye(18.6, 18)]}
        </g>
      </g></g></g>
      <path fill="currentColor" fillRule="evenodd" d="M15 1.2h2A9.8 9.8 0 0 1 26.8 11v10A9.8 9.8 0 0 1 17 30.8h-2A9.8 9.8 0 0 1 5.2 21V11A9.8 9.8 0 0 1 15 1.2zM15 4.2A6.8 6.8 0 0 0 8.2 11v10A6.8 6.8 0 0 0 15 27.8h2A6.8 6.8 0 0 0 23.8 21V11A6.8 6.8 0 0 0 17 4.2z" />
    </svg>
  );
}
