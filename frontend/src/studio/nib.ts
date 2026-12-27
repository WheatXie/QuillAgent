import type { Mark, Point } from "./protocol";
import { bounds } from "./coordinates.ts";
export type PenStyle = NonNullable<Mark["stroke_style"]>;
export type Sheet = { width: number; height: number };
const cap = (n: number, low: number, high: number) => Math.min(high, Math.max(low, n));
const mix = (a: Point, b: Point, t: number): Point => [
  a[0] + (b[0] - a[0]) * t,
  a[1] + (b[1] - a[1]) * t,
];
const scale = ([x, y]: Point, { width, height }: Sheet): Point => [x * width, y * height];
const length = (a: Point, b: Point) => Math.hypot(b[0] - a[0], b[1] - a[1]);
const str = (p: Point) => p.map((n) => Math.round(n * 100) / 100).join(" ");
const curve = (a: Point, b: Point, c: Point, d: Point, t: number) =>
  mix(mix(mix(a, b, t), mix(b, c, t), t), mix(mix(b, c, t), mix(c, d, t), t), t);
function sample(count: number, fn: (t: number) => Point): Point[] {
  return Array.from({ length: count + 1 }, (_, i) => fn(i / count));
}
/** 相对纸张的采样距离。先跳过过近的点，再用保端点的二次曲线消掉折角。 */
export function soften(points: Point[], paper: Sheet, pen: PenStyle = "hand") {
  if (points.length < 3) return points;
  const knots: Point[] = [points[0]];
  const min = pen === "hand" ? 1.7 : 0.55;
  for (const p of points.slice(1, -1)) {
    if (length(scale(knots.at(-1)!, paper), scale(p, paper)) >= min) knots.push(p);
  }
  const end = points.at(-1)!;
  if (length(scale(knots.at(-1)!, paper), scale(end, paper)) < min * 0.5 && knots.length > 1)
    knots.pop();
  knots.push(end);
  if (knots.length === 2) return knots;
  const out = [knots[0]];
  let prev = knots[0];
  for (let i = 1; i < knots.length - 1; i++) {
    const b = knots[i];
    const next = i === knots.length - 2 ? end : mix(b, knots[i + 1], 0.5);
    const len =
      length(scale(prev, paper), scale(b, paper)) + length(scale(b, paper), scale(next, paper));
    const count = cap(Math.ceil(len / 2), 2, 18);
    for (let k = 1; k <= count; k++) {
      const t = k / count;
      out.push(mix(mix(prev, b, t), mix(b, next, t), t));
    }
    prev = next;
  }
  out[out.length - 1] = end;
  return out.length <= 2048 ? out : sample(2047, (t) => out[Math.round(t * (out.length - 1))]);
}
/** 用笔迹的 ASCII 标识固定每次落笔的姿态。与 curves.py 同步按 32 位无符号数运算。 */
function variation(id: string) {
  let seed = 2166136261;
  for (const ch of id) seed = Math.imul(seed ^ ch.charCodeAt(0), 16777619);
  return () => {
    seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0;
    return seed / 2147483648 - 1;
  };
}
function arcLift(mark: Mark, distance: number, next: () => number) {
  if (mark.bend != null) return mark.bend * distance;
  if (mark.stroke_style !== "hand") return 0;
  const sign = next() < 0 ? -1 : 1;
  const base =
    mark.kind === "arrow" ? Math.min(distance * 0.112, 24) : Math.min(distance * 0.014, 2);
  return sign * base * (1 + 0.42 * next());
}
export function bendAt(mark: Mark, p: Point, paper: Sheet) {
  const [a, b] = mark.points.map((point) => scale(point, paper));
  const [x, y] = scale(p, paper),
    dx = b[0] - a[0],
    dy = b[1] - a[1];
  return cap(((y - a[1]) * dx - (x - a[0]) * dy) / Math.max(1, dx * dx + dy * dy), -0.4, 0.4);
}
/** 和后端 curves.py 共用一个几何约定。中点控制弯曲，箭头沿落点的真实切线。 */
export function trace(mark: Mark, paper: Sheet): Point[][] {
  const { width: w, height: h } = paper;
  if (mark.kind === "pen") return [mark.points.map((p) => scale(p, paper))];
  const next = variation(mark.id);
  const [a, z] = mark.points.map((p) => scale(p, paper));
  const { x, y, r, b } = bounds([a, z].map(([u, v]) => [u / w, v / h] as Point));
  const l = x * w,
    t = y * h,
    u = r * w,
    v = b * h,
    cx = (l + u) / 2,
    cy = (t + v) / 2,
    rx = (u - l) / 2,
    ry = (v - t) / 2;
  const clamp = ([px, py]: Point): Point => [cap(px, 0, w), cap(py, 0, h)];
  if (mark.kind === "ellipse") {
    const seam = next() * Math.PI;
    const sweep = Math.PI * (2.076 + 0.048 * next());
    const skew = Math.min(ry * 0.15, rx * 0.085, 3.2) * next();
    const drift = Math.min(ry * 0.12, 1.8) * next();
    const bow = Math.min(rx * 0.025, ry * 0.08, 2.8) * next();
    return [
      sample(84, (f) => {
        const q = seam + f * sweep;
        return clamp([
          cx + Math.cos(q) * (rx + bow * Math.sin(3 * q + seam)),
          cy + ry * Math.sin(q) - skew * Math.cos(q) + drift * (f - 0.5),
        ]);
      }),
    ];
  }
  if (mark.kind === "box") {
    const d = Math.min(rx * 0.52, ry * 0.52, 10) * (1 + 0.25 * next());
    const bow = Math.min(ry * 0.085, rx * 0.065, 2.1);
    const nudge = () => next() * bow;
    const path: Point[] = [[l + d, t]];
    const c = (p: Point, q: Point, last: Point, count = 9) => {
      const first = path.at(-1)!;
      path.push(...sample(count, (f) => curve(first, p, q, last, f)).slice(1));
    };
    c([cx, t + nudge()], [cx, t + nudge()], [u - d, t]);
    c([u - 0.34 * d, t], [u, t + 0.42 * d], [u, t + d]);
    c([u + nudge(), cy], [u + nudge(), cy], [u, v - d]);
    c([u, v - 0.36 * d], [u - 0.34 * d, v], [u - d, v]);
    c([cx, v + nudge()], [cx, v + nudge()], [l + d, v]);
    c([l + 0.4 * d, v], [l, v - 0.4 * d], [l, v - d]);
    c([l + nudge(), cy], [l + nudge(), cy], [l, t + d]);
    c([l, t + 0.31 * d], [l + 0.4 * d, t], [l + d, t]);
    return [path.map(clamp)];
  }
  const dist = length(a, z);
  if (dist < 0.05) return [[a, z]];
  const dx = (z[0] - a[0]) / dist,
    dy = (z[1] - a[1]) / dist,
    lift = arcLift(mark, dist, next);
  const center: Point = [(a[0] + z[0]) * 0.5 - 2 * dy * lift, (a[1] + z[1]) * 0.5 + 2 * dx * lift];
  const shaft = sample(36, (f) => clamp(mix(mix(a, center, f), mix(center, z, f), f)));
  if (mark.kind !== "arrow") return [shaft];
  const tip = Math.atan2(z[1] - shaft[34][1], z[0] - shaft[34][0]);
  const hand = mark.stroke_style === "hand" && mark.bend == null;
  const size = Math.min(dist * 0.38, 22, 6 + mark.width * 3);
  const wing = (offset: number): Point[] => {
    const angle = tip + offset + (hand ? next() * 0.065 : 0);
    const reach = size * (hand ? 1 + next() * 0.12 : 1);
    const root: Point = [z[0] - reach * Math.cos(angle), z[1] - reach * Math.sin(angle)];
    const knee = mix(root, z, 0.45);
    const inset = mark.stroke_style === "hand" ? Math.sign(offset) * size * 0.085 : 0;
    const elbow: Point = [knee[0] + Math.sin(angle) * inset, knee[1] - Math.cos(angle) * inset];
    return sample(7, (f) => clamp(mix(mix(root, elbow, f), mix(elbow, z, f), f)));
  };
  return [shaft, [...wing(0.48), ...wing(-0.48).reverse().slice(1)]];
}
export function pathData(pts: Point[]) {
  return pts.length ? "M" + pts.map(str).join(" L") : "";
}

/** 以路径长度控制收笔，不依赖设备事件频率。线条中段略饱满，左右轮廓用圆帽闭合。 */
export function outline(points: Point[], width: number) {
  if (points.length < 3) return "";
  const distances = [0];
  for (let i = 1; i < points.length; i++)
    distances.push(distances[i - 1] + length(points[i], points[i - 1]));
  const total = distances.at(-1)!;
  if (total < width * 1.4) return "";
  const left: Point[] = [],
    right: Point[] = [];
  for (let i = 0; i < points.length; i++) {
    const [x, y] = points[i],
      a = points[Math.max(i - 1, 0)],
      b = points[Math.min(i + 1, points.length - 1)];
    const d = Math.max(0.001, length(a, b));
    const tx = (b[0] - a[0]) / d,
      ty = (b[1] - a[1]) / d;
    const fraction = distances[i] / total;
    const taper =
      1 -
      0.28 * Math.exp(-distances[i] / (width * 2.8)) -
      0.52 * Math.exp(-(total - distances[i]) / (width * 3.1));
    const radius =
      width *
      0.5 *
      taper *
      (1 + 0.09 * Math.sin(fraction * Math.PI * 2) * Math.sin(fraction * Math.PI) + 0.07 * ty * tx);
    left.push([x - ty * radius, y + tx * radius]);
    right.push([x + ty * radius, y - tx * radius]);
  }
  const arc = (p: Point, q: Point) => {
    const r = length(p, q) * 0.501;
    return " A" + r + " " + r + " 0 0 0 " + str(q);
  };
  return (
    pathData(left) +
    arc(left.at(-1)!, right.at(-1)!) +
    right
      .reverse()
      .slice(1)
      .map((p) => " L" + str(p))
      .join("") +
    arc(right.at(-1)!, left[0]) +
    " Z"
  );
}
