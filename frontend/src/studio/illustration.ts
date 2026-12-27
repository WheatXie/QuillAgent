import { bounds, relatives } from "./coordinates.ts";
import { uniqueId, type Content, type Mark, type Point } from "./protocol.ts";
import type { Sheet } from "./nib";

export const maxNotes = 2500;
export const corners = ["nw", "ne", "sw", "se"] as const;
export type Corner = (typeof corners)[number];
const unit = (value: number) => Math.max(0, Math.min(1, value));

/** 只把整组均为自由笔的独立插画作为可缩放图层。原文锚点、引线和文字沿用原交互。 */
export function illustration(marks: Mark[], selected: Mark | undefined | null) {
  if (!selected?.group_id || selected.kind !== "pen") return null;
  const group = relatives(marks, selected);
  return group.length && group.every((m) => m.kind === "pen" && !m.regions?.length) ? group : null;
}

export function artBounds(group: Mark[]) {
  return bounds(group.flatMap((mark) => mark.points));
}

function clearance(low: number, high: number, origin: number) {
  return Math.min(
    low < origin ? origin / (origin - low) : Infinity,
    high > origin ? (1 - origin) / (high - origin) : Infinity,
  );
}

/** 拖角时对角固定。按钮从中心缩放，靠近纸边时只做必要的整体平移。 */
export function scaleArt(group: Mark[], ratio: number, anchor?: Point) {
  const { x, y, r, b } = artBounds(group);
  const size = Math.max(r - x, b - y);
  if (size === 0 || !Number.isFinite(ratio)) return group;
  const [cx, cy] = anchor ?? [(x + r) / 2, (y + b) / 2];
  const max = anchor ? Math.min(clearance(x, r, cx), clearance(y, b, cy)) : 1 / size;
  const min = Math.min(1, 0.025 / size);
  const scale = Math.min(max, Math.max(min, ratio));
  if (Math.abs(scale - 1) < 1e-8) return group;
  const left = Math.max(0, Math.min(1 - (r - x) * scale, cx + (x - cx) * scale));
  const top = Math.max(0, Math.min(1 - (b - y) * scale, cy + (y - cy) * scale));
  return group.map<Mark>((mark) => ({
    ...mark,
    width: Math.max(0.5, Math.min(12, mark.width * scale)),
    points: mark.points.map(([u, v]) => [
      unit(left + (u - x) * scale),
      unit(top + (v - y) * scale),
    ]),
  }));
}

export function resizeArt(group: Mark[], corner: Corner, start: Point, end: Point, paper: Sheet) {
  const { x, y, r, b } = artBounds(group);
  const west = corner.endsWith("w");
  const north = corner.startsWith("n");
  const vx = (west ? x - r : r - x) * paper.width;
  const vy = (north ? y - b : b - y) * paper.height;
  const change =
    ((end[0] - start[0]) * paper.width * vx + (end[1] - start[1]) * paper.height * vy) /
    Math.max(0.001, vx * vx + vy * vy);
  return scaleArt(group, 1 + change, [west ? r : x, north ? b : y]);
}

/** 新的一组保留原笔序和压力。空间不足时向页面内侧错开。 */
export function copyArt(group: Mark[]) {
  const { x, y, r, b } = artBounds(group);
  const offset = (low: number, high: number) =>
    1 - high >= 0.035 || 1 - high > low ? Math.min(0.035, 1 - high) : -Math.min(0.035, low);
  const dx = offset(x, r);
  const dy = offset(y, b);
  const id = uniqueId();
  return group.map<Mark>((mark, index) => ({
    ...mark,
    id: index ? uniqueId() : id,
    group_id: id,
    author: "user",
    points: mark.points.map(([u, v]) => [unit(u + dx), unit(v + dy)]),
    pressures: mark.pressures?.slice() ?? mark.pressures,
  }));
}

/** 从服务端采纳结果倒推每一幅新增插画的撤销状态，不回滚同批的文字、图解或旧批注。 */
export function artHistory<T extends Content>(before: T | undefined, saved: T): T[] {
  if (before?.kind !== "notes" || saved.kind !== "notes") return [];
  const prior = new Set(before.items.flatMap((mark) => [mark.id, mark.group_id]));
  const groups = new Map<string, Mark[]>();
  for (const mark of saved.items) {
    if (!mark.group_id || prior.has(mark.group_id)) continue;
    const group = groups.get(mark.group_id);
    if (group) group.push(mark);
    else groups.set(mark.group_id, [mark]);
  }
  const history: T[] = [];
  let items = saved.items;
  for (const [id, group] of [...groups].reverse()) {
    if (group.some((mark) => mark.kind !== "pen" || prior.has(mark.id))) continue;
    items = items.filter((mark) => mark.group_id !== id);
    history.unshift({ ...saved, items });
  }
  return history;
}
