import type { Point, Mark } from "./protocol";

const unit = (value: number) => Math.min(1, Math.max(0, value));
export function pagePoint(
  x: number,
  y: number,
  rect: { left: number; top: number; width: number; height: number },
  rotation: number,
): Point {
  const u = unit((x - rect.left) / Math.max(rect.width, 1));
  const v = unit((y - rect.top) / Math.max(rect.height, 1));
  switch (((rotation % 360) + 360) % 360) {
    case 90:
      return [v, 1 - u];
    case 180:
      return [1 - u, 1 - v];
    case 270:
      return [1 - v, u];
    default:
      return [u, v];
  }
}
export function bounds(points: Point[]) {
  let x = 1,
    y = 1,
    r = 0,
    b = 0;
  for (const [u, v] of points) {
    x = Math.min(x, u);
    y = Math.min(y, v);
    r = Math.max(r, u);
    b = Math.max(b, v);
  }
  return { x, y, r, b };
}
/** 移动整条笔迹时先限制位移，边缘不会挤扁原形。 */
export function translated(points: Point[], from: Point, to: Point): Point[] {
  const { x, y, r, b } = bounds(points);
  const dx = Math.max(-x, Math.min(1 - r, to[0] - from[0]));
  const dy = Math.max(-y, Math.min(1 - b, to[1] - from[1]));
  return points.map(([a, c]) => [unit(a + dx), unit(c + dy)]);
}
export function viable(mark: Mark, width: number, height: number) {
  const { x, y, r, b } = bounds(mark.points);
  const w = (r - x) * width,
    h = (b - y) * height;
  if (mark.kind === "note" || mark.kind === "label") return true;
  if (mark.kind === "highlight" || mark.kind === "ellipse" || mark.kind === "box")
    return Math.min(w, h) > 1 && Math.max(w, h) > 3;
  return Math.hypot(w, h) > 3;
}
export function extendStroke(before: Point[], pt: Point): Point[] {
  // 超长笔迹均匀抽稀，继续采集，不会在第 2048 点截断。
  const reduced = before.length >= 2048 ? before.filter((_, i) => i % 2 === 0) : before;
  return [...reduced, pt];
}
