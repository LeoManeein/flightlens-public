"use client";
import { useEffect, useRef } from "react";
import { LAND } from "@/lib/land";
import type { TripState } from "@/lib/trips";

type End = { code: string; label?: string; lat: number; lon: number; own?: boolean };
/** `path`: home, then every stop in order, and home again for a trip with several. `own`: reached without a flight. */
export type Route = { key: string; path: End[]; state: TripState };
type Leg = { from: End; to: End; own: boolean };
type Vec = [number, number, number];

const RAD = Math.PI / 180;
const unit = (lon: number, lat: number): Vec => [Math.cos(lat * RAD) * Math.sin(lon * RAD), Math.sin(lat * RAD), Math.cos(lat * RAD) * Math.cos(lon * RAD)];

/** Even dots on land, from the 2-degree grid in lib/land.ts. */
const DOTS: Vec[] = (() => {
  const bits = atob(LAND), dots: Vec[] = [];
  const land = (lon: number, lat: number) => {
    const i = Math.min(89, Math.floor((90 - lat) / 2)) * 180 + Math.min(179, Math.floor((lon + 180) / 2));
    return (bits.charCodeAt(i >> 3) >> (7 - (i % 8))) & 1;
  };
  for (let lat = -58; lat < 84; lat += 2) {
    const n = Math.round(180 * Math.cos(lat * RAD));
    for (let i = 0; i < n; i++) { const lon = -180 + ((i + 0.5) * 360) / n; if (land(lon, lat)) dots.push(unit(lon, lat)); }
  }
  return dots;
})();

export const LINES: Record<TripState, { color: string; width: number; dash: number[] }> = {
  good: { color: "--accent", width: 2.6, dash: [] }, over: { color: "--ink", width: 1.7, dash: [] }, priced: { color: "--ink", width: 1.7, dash: [] },
  failed: { color: "--muted", width: 1.7, dash: [8, 6] }, none: { color: "--muted", width: 1.7, dash: [12, 5, 2, 5] }, empty: { color: "--muted", width: 1.7, dash: [12, 5, 2, 5, 2, 5] }, new: { color: "--muted", width: 1.7, dash: [0.1, 7] },
  past: { color: "--muted", width: 1.7, dash: [2, 9] },
};

const pathOf = (x: Leg) => `${x.from.code}|${x.to.code}`;
/** The lines of a route: one for each two places it joins, always in the same direction, however often they are flown. */
const legsOf = (r: Route) => [...new Map(r.path.slice(1).map((b, i): [string, Leg] => {
  const a = r.path[i], leg = a.code < b.code ? { from: a, to: b, own: !!b.own } : { from: b, to: a, own: !!b.own };
  return [`${pathOf(leg)}|${leg.own}`, leg];
})).values()];
const stopsOf = (r: Route) => [...new Map(r.path.slice(1).filter((p) => p.code !== r.path[0].code).map((p) => [p.label ?? p.code, p])).values()];

const radius = (w: number, h: number) => Math.min(w, h - 60) * 0.43;
const tilt = (lat: number) => Math.max(-70, Math.min(70, lat));
const GLIDE = 600;       // ms for a spin to lose about two thirds of its speed: higher means less friction
const MAX_SPIN = 0.5;    // degrees per ms

/** The routes being considered. Draws only when something changes: a selection, a drag, a resize or the theme. */
export default function Globe({ routes, selected, onSelect }: { routes: Route[]; selected: string | null; onSelect: (key: string) => void }) {
  const canvas = useRef<HTMLCanvasElement>(null);
  const cam = useRef<[number, number] | null>(null);
  const frame = useRef(0);
  const hits = useRef<[number, number, string][]>([]);
  const drag = useRef<{ x: number; y: number; cam: [number, number]; moved: boolean; trail: { t: number; cam: [number, number] }[] } | null>(null);
  const paint = useRef<() => void>(() => {});

  useEffect(() => {
    const cv = canvas.current!;
    const draw = () => { hits.current = drawGlobe(cv, cam.current ?? [-45, 32], routes, selected); };
    paint.current = draw;
    if (cam.current) draw();
    const size = new ResizeObserver(draw), theme = new MutationObserver(draw);
    size.observe(cv);
    theme.observe(document.documentElement, { attributeFilter: ["data-theme"] });
    let live = true;
    document.fonts.ready.then(() => { if (live) draw(); });
    return () => { live = false; size.disconnect(); theme.disconnect(); };
  }, [routes, selected]);

  // Turn to a route when it's picked, and leave the globe alone when only prices change.
  const route = routes.find((r) => r.key === selected), ends = route && [route.path[0], ...stopsOf(route)].flatMap((p) => [p.lon, p.lat]).join();
  useEffect(() => {
    const draw = () => paint.current();
    if (ends) {
      // Halfway between home and the middle of the stops.
      const at = ends.split(",").map(Number), [a, ...stops] = at.flatMap((lon, i) => i % 2 ? [] : [unit(lon, at[i + 1])]);
      const mid = [0, 1, 2].map((i) => stops.reduce((sum, p) => sum + p[i], 0)), far = Math.hypot(...mid) || 1;
      const m = a.map((x, i) => x + mid[i] / far), len = Math.hypot(...m) || 1;
      const to: [number, number] = [Math.atan2(m[0], m[2]) / RAD, Math.max(-15, Math.min(50, Math.asin(m[1] / len) / RAD - 8))];
      const from = cam.current;
      if (!from || matchMedia("(prefers-reduced-motion: reduce)").matches) { cam.current = to; draw(); } else {
        const turn = ((to[0] - from[0] + 540) % 360 + 360) % 360 - 180, start = performance.now();
        if (Math.abs(turn) < 0.01 && Math.abs(to[1] - from[1]) < 0.01) draw();
        else {
          const step = (now: number) => {
            const f = Math.min(1, Math.max(0, (now - start) / 800)), e = 1 - (1 - f) ** 3;
            cam.current = [from[0] + turn * e, from[1] + (to[1] - from[1]) * e];
            draw();
            if (f < 1) frame.current = requestAnimationFrame(step);
          };
          frame.current = requestAnimationFrame(step);
        }
      }
    } else draw();
    return () => cancelAnimationFrame(frame.current);
  }, [selected, ends]);

  /** Let go of a moving globe and it keeps turning, slowing down gently. Holding it still first stops it. */
  const glide = (trail: { t: number; cam: [number, number] }[]) => {
    const a = trail[0], b = trail[trail.length - 1];
    if (!a || b.t - a.t < 8 || matchMedia("(prefers-reduced-motion: reduce)").matches) return;
    let speed = [0, 1].map((i) => Math.max(-MAX_SPIN, Math.min(MAX_SPIN, (b.cam[i] - a.cam[i]) / (b.t - a.t))));
    let last = performance.now();
    const step = (now: number) => {
      const dt = Math.min(50, Math.max(0, now - last)), slow = Math.exp(-dt / GLIDE);
      last = now;
      const [lon, lat] = cam.current!;
      cam.current = [lon + speed[0] * dt, tilt(lat + speed[1] * dt)];
      speed = [speed[0] * slow, speed[1] * slow];
      paint.current();
      if (Math.hypot(speed[0], speed[1]) > 0.002) frame.current = requestAnimationFrame(step);
    };
    frame.current = requestAnimationFrame(step);
  };

  return (
    <canvas ref={canvas} role="img" aria-label="Globe with the routes you are considering. The same trips are in the list."
      className="block h-full w-full cursor-grab touch-pan-y active:cursor-grabbing"
      onPointerDown={(e) => {
        cancelAnimationFrame(frame.current);
        drag.current = { x: e.clientX, y: e.clientY, cam: cam.current ?? [-45, 32], moved: false, trail: [] };
        e.currentTarget.setPointerCapture(e.pointerId);
      }}
      onPointerMove={(e) => {
        const d = drag.current;
        if (!d) return;
        const x = e.clientX - d.x, y = e.clientY - d.y;
        if (Math.hypot(x, y) > 4) d.moved = true;
        if (!d.moved) return;
        const turn = 1 / (radius(e.currentTarget.clientWidth, e.currentTarget.clientHeight) * RAD);  // the surface keeps up with the pointer
        cam.current = [d.cam[0] - x * turn, tilt(d.cam[1] + y * turn)];
        d.trail = [...d.trail.filter((p) => e.timeStamp - p.t < 100), { t: e.timeStamp, cam: cam.current }];
        paint.current();
      }}
      onPointerUp={(e) => {
        const box = e.currentTarget.getBoundingClientRect(), x = e.clientX - box.left, y = e.clientY - box.top;
        if (drag.current && !drag.current.moved) {
          let near = 18, key = null;
          for (const [hx, hy, k] of hits.current) { const d = Math.hypot(hx - x, hy - y); if (d < near) { near = d; key = k; } }
          if (key) onSelect(key);
        } else if (drag.current) glide(drag.current.trail.filter((p) => e.timeStamp - p.t < 100));
        drag.current = null;
      }}
      onPointerCancel={() => { drag.current = null; }} />
  );
}

function drawGlobe(cv: HTMLCanvasElement, cam: [number, number], routes: Route[], selected: string | null) {
  const hits: [number, number, string][] = [];
  const w = cv.clientWidth, h = cv.clientHeight, ratio = devicePixelRatio || 1, cx = cv.getContext("2d");
  if (!w || !h || !cx) return hits;
  if (cv.width !== Math.round(w * ratio) || cv.height !== Math.round(h * ratio)) { cv.width = Math.round(w * ratio); cv.height = Math.round(h * ratio); }
  const style = getComputedStyle(document.documentElement), css = (name: string) => style.getPropertyValue(name).trim();
  cx.setTransform(ratio, 0, 0, ratio, 0, 0);
  cx.clearRect(0, 0, w, h);
  const r = radius(w, h), X = w / 2, Y = (h - 24) / 2;
  const ca = Math.cos(cam[0] * RAD), sa = Math.sin(cam[0] * RAD), cb = Math.cos(cam[1] * RAD), sb = Math.sin(cam[1] * RAD);
  const turn = (p: Vec): Vec => { const x = p[0] * ca - p[2] * sa, z = p[0] * sa + p[2] * ca; return [x, p[1] * cb - z * sb, p[1] * sb + z * cb]; };

  cx.fillStyle = css("--card"); cx.strokeStyle = css("--line"); cx.lineWidth = 1;
  cx.beginPath(); cx.arc(X, Y, r, 0, 7); cx.fill(); cx.stroke();
  cx.fillStyle = css("--faint");
  for (const p of DOTS) {
    const o = turn(p);
    if (o[2] > 0.02) { cx.beginPath(); cx.arc(X + o[0] * r, Y - o[1] * r, r * 0.0085 * (0.45 + 0.55 * o[2]), 0, 7); cx.fill(); }
  }

  type Label = { text: string; at: Vec; trips: number; picked: boolean; home: boolean; key?: string };
  const labels = new Map<string, Label>();
  const nameOf = (p: End) => p.label ?? p.code;
  for (const route of [...routes].sort((a, b) => Number(a.key === selected) - Number(b.key === selected))) {
    const on = route.key === selected, home = route.path[0];
    for (const leg of legsOf(route)) {
      const P = unit(leg.from.lon, leg.from.lat), Q = unit(leg.to.lon, leg.to.lat);
      const angle = Math.acos(Math.max(-1, Math.min(1, P[0] * Q[0] + P[1] * Q[1] + P[2] * Q[2])));
      if (angle <= 0.001 || angle >= Math.PI - 0.001) continue;
      // Trips on the same route fan out so each can be seen and picked.
      const same = routes.filter((x) => legsOf(x).some((l) => pathOf(l) === pathOf(leg)));
      const side = [P[1] * Q[2] - P[2] * Q[1], P[2] * Q[0] - P[0] * Q[2], P[0] * Q[1] - P[1] * Q[0]].map((x) => x / Math.sin(angle));
      // A line that would run over another stop of the trip bends around it, so it doesn't seem to call there.
      const over = stopsOf(route).filter((s) => s.code !== leg.from.code && s.code !== leg.to.code).map((s) => unit(s.lon, s.lat))
        .filter((s) => [P, Q].every((end) => s[0] * end[0] + s[1] * end[1] + s[2] * end[2] > Math.cos(angle)))
        .map((s) => s[0] * side[0] + s[1] * side[1] + s[2] * side[2]).find((d) => Math.abs(d) < 0.05);
      const bow = over != null ? (over > 0 ? -0.2 : 0.2) : (same.indexOf(route) - (same.length - 1) / 2) * (same.length > 1 ? 0.16 : 0);
      let pen = false;
      cx.beginPath();
      for (let k = 0; k <= 70; k++) {
        const f = k / 70, e = Math.sin((1 - f) * angle) / Math.sin(angle), g = Math.sin(f * angle) / Math.sin(angle);
        const o = turn([0, 1, 2].map((m) => P[m] * e + Q[m] * g + side[m] * bow * Math.sin(f * Math.PI) * Math.min(1, angle * 1.6)) as Vec);
        const up = 1 + Math.sin(f * Math.PI) * angle * 0.085, x = o[0] * up, y = o[1] * up, seen = o[2] > 0 || x * x + y * y > 1;
        if (seen) { if (pen) cx.lineTo(X + x * r, Y - y * r); else cx.moveTo(X + x * r, Y - y * r); hits.push([X + x * r, Y - y * r, route.key]); }
        pen = seen;
      }
      const line = LINES[route.state];
      cx.strokeStyle = css(leg.own ? "--muted" : line.color); cx.lineWidth = leg.own ? 1 : line.width + (on ? 1.4 : 0); cx.lineCap = route.state === "new" ? "round" : "butt";
      cx.setLineDash(leg.own ? [] : line.dash); cx.stroke(); cx.setLineDash([]);
    }
    for (const stop of stopsOf(route)) {
      const end = labels.get(nameOf(stop)) ?? { text: nameOf(stop), at: turn(unit(stop.lon, stop.lat)), trips: 0, picked: false, home: false, key: route.key };
      end.trips++;
      if (on) { end.picked = true; end.key = route.key; }
      labels.set(nameOf(stop), end);
    }
    if (!labels.has(nameOf(home))) labels.set(nameOf(home), { text: nameOf(home), at: turn(unit(home.lon, home.lat)), trips: 0, picked: false, home: true });
  }

  // Place each label where it covers no other label and as little of the routes as possible. One that can't fit is left to the list.
  cx.font = `500 13px ${getComputedStyle(cv).fontFamily}`;
  cx.textBaseline = "middle";
  const lines = [...hits], shown = [...labels.values()].filter((l) => l.at[2] > 0.03).sort((a, b) => Number(b.picked) - Number(a.picked));
  const taken: number[][] = shown.map((l) => [X + l.at[0] * r - 5, Y - l.at[1] * r - 5, 10, 10]);
  for (const l of shown) {
    const x = X + l.at[0] * r, y = Y - l.at[1] * r, text = l.trips > 1 ? `${l.text}, ${l.trips} trips` : l.text, W = cx.measureText(text).width + 12;
    const near = l.home ? [[8, 15], [-W / 2, 24]] : l.at[0] < 0 && x > W + 20 ? [[-W - 7, 0], [8, 0]] : [[8, 0], [-W - 7, 0]];
    const tries = [...near, [8, -14], [-W - 7, -14], [8, 18], [-W - 7, 18], [-W / 2, -24], [-W / 2, 26], [14, 40], [-W - 14, 40], [14, -40], [-W - 14, -40]];
    const free = ([dx, dy]: number[]) => {
      const a = [x + dx, y + dy - 10];
      return a[0] > 2 && a[0] + W < w - 2 && taken.every((b) => (Math.abs(b[0] + 5 - x) < 1 && Math.abs(b[1] + 5 - y) < 1)
        || a[0] > b[0] + b[2] || a[0] + W < b[0] || a[1] > b[1] + b[3] || a[1] + 20 < b[1]);
    };
    const covered = ([dx, dy]: number[]) => lines.filter((p) => p[0] > x + dx - 3 && p[0] < x + dx + W + 3 && p[1] > y + dy - 13 && p[1] < y + dy + 13).length;
    const spot = tries.filter(free).map((t, i) => ({ t, cost: covered(t) * 2 + i })).sort((a, b) => a.cost - b.cost)[0]?.t;
    cx.fillStyle = css("--ink"); cx.beginPath(); cx.arc(x, y, l.picked ? 5 : 3.5, 0, 7); cx.fill();
    if (!spot) continue;
    const lx = x + spot[0], ly = y + spot[1];
    taken.push([lx, ly - 10, W, 20]);
    if (Math.abs(spot[1]) > 30) {
      cx.strokeStyle = css("--muted"); cx.lineWidth = 1; cx.beginPath(); cx.moveTo(x, y); cx.lineTo(spot[0] < 0 ? lx + W : lx, ly); cx.stroke();
    }
    cx.fillStyle = css(l.picked ? "--ink" : "--panel"); cx.fillRect(lx, ly - 10, W, 20);
    cx.fillStyle = css(l.picked ? "--panel" : "--ink"); cx.fillText(text, lx + 6, ly + 0.5);
    if (l.key) for (let k = 0; k <= W; k += 10) hits.push([lx + k, ly, l.key]);
  }
  return hits;
}
