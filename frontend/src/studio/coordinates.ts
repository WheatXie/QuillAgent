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
  if (Math.abs(dx) + Math.abs(dy) < 1e-10) return points;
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
export function extendStroke<T>(before: T[], pt: T): T[] {
  // 超长笔迹均匀抽稀，继续采集，不会在第 2048 点截断。
  const reduced = before.length >= 2048 ? before.filter((_, i) => i % 2 === 0) : before;
  return [...reduced, pt];
}

/** 目录按一次有意义的操作归组。旧批注没有组 ID，保持原有颗粒度。 */
export function catalog(marks: Mark[]) {
  const groups = new Map<string, Mark[]>();
  for (const item of marks) {
    const key = item.group_id ? "g/" + item.page + "/" + item.group_id : "m/" + item.id;
    const list = groups.get(key);
    if (list) list.push(item);
    else groups.set(key, [item]);
  }
  return [...groups.values()]
    .map((items) => {
      const anchor = items.find((m) => m.regions?.length) ?? items[0];
      const drawing = anchor.group_id && items.every((m) => m.kind === "pen");
      const label =
        anchor.text ||
        (drawing
          ? "手绘插画 · " + items.length + " 笔"
          : items
              .filter((m) => m.kind === "label")
              .map((m) => m.text)
              .join(" → "));
      return { anchor, label, count: items.length };
    })
    .sort(({ anchor: a }, { anchor: b }) => a.page - b.page || a.points[0][1] - b.points[0][1]);
}
export function relatives(items: Mark[], mark: Mark) {
  return mark.group_id
    ? items.filter((m) => m.group_id === mark.group_id && m.page === mark.page)
    : [mark];
}

/** 锚在原文上的批注不能平移。自由图解的所有点按相同的偏移量移动。 */
export function shiftedDiagram(items: Mark[], mark: Mark, from: Point, to: Point): Mark[] | null {
  if (!mark.group_id) return null;
  const group = relatives(items, mark);
  if (
    !group.length ||
    (group.length < 2 && mark.kind !== "pen") ||
    group.some((m) => m.regions?.length)
  )
    return null;
  const original = group.flatMap((m) => m.points);
  const points = translated(original, from, to);
  if (original === points) return group;
  let index = 0;
  return group.map((m) => {
    const start = index;
    index += m.points.length;
    return { ...m, points: points.slice(start, index) };
  });
}

export function replaceMarks(items: Mark[], changed: Mark[]) {
  const byId = new Map(changed.map((m) => [m.id, m]));
  return items.map((m) => byId.get(m.id) ?? m);
}
