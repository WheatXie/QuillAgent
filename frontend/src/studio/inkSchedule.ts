import type { ProposalStep } from "./assistant";

export type Position = { x: number; y: number };
export type Region = Pick<DOMRect, "left" | "right" | "top" | "bottom">;
export interface Drawing {
  area: Region;
  page: number;
  keys: Set<string>;
}
export interface Stroke {
  entry: Position;
  exit: Position;
  length: number;
  advance: (ratio: number) => Position;
  restore: () => void;
}
export const maxPens = 3;
export function drawable(step: ProposalStep) {
  return ["illustrate", "diagram", "draw"].includes(step.operation);
}

/** 只有整组笔迹都在可视范围内时才可并行。按完整包围框留出指针及抬笔空间。 */
export function canJoin(running: Drawing[], candidate: Drawing, view: Region) {
  const { area: b, page, keys } = candidate;
  if (
    running.length >= maxPens ||
    b.left < view.left ||
    b.right > view.right ||
    b.top < view.top ||
    b.bottom > view.bottom
  )
    return false;
  return running.every(({ area: a, page: other, keys: seen }) => {
    if (page !== other || [...keys].some((id) => seen.has(id))) return false;
    const x = Math.max(0, b.left - a.right, a.left - b.right);
    const y = Math.max(0, b.top - a.bottom, a.top - b.bottom);
    // 28 × 32 的指针，加上入场水平 16、垂直 19 的抬笔余量。
    return x >= 44 || y >= 52;
  });
}

export function timeForBatch(left: number, parallel: number, spent: number) {
  return Math.min(4400, Math.max(700, (8400 - spent) / Math.max(1, left - parallel + 1)));
}

const unit = (n: number) => Math.max(0, Math.min(1, n));

/** 一组共用线性时钟。长线多留时间，细节之间短暂提笔，不为每一笔启动新动画。 */
export function scheduleStrokes(strokes: Stroke[], limit: number) {
  let duration = 0;
  const spans = strokes.map((stroke, i) => {
    const { entry } = stroke;
    const from = i ? strokes[i - 1].exit : { x: entry.x + 16, y: entry.y - 19 };
    const distance = Math.hypot(entry.x - from.x, entry.y - from.y);
    const start = duration;
    const down = start + (i ? Math.min(110, 22 + 5 * Math.sqrt(distance)) : 240);
    duration = down + Math.min(640, 56 + stroke.length * 1.12);
    return { stroke, start, down, end: duration, from, distance };
  });
  const lift = duration;
  duration += 130;
  const total = Math.min(duration, limit);
  let index = 0;
  function at(elapsed: number) {
    const t = unit(elapsed / total) * duration;
    // 跨帧时把略过的笔画收完整，确保每一笔恰好完成一次。
    while (index < spans.length && t >= spans[index].end) {
      spans[index++].stroke.advance(1);
    }
    if (index === spans.length) {
      const p = unit((t - lift) / 130);
      // SVG 返回的 DOMPoint 在原型上提供坐标，不能通过对象展开读取。
      const { x, y } = strokes.at(-1)!.exit;
      return { x, y, turn: 0, scale: 0.88 + p * 0.12, opacity: 1 - p };
    }
    const { stroke, start, down, end, from, distance } = spans[index];
    if (t < down) {
      const u = unit((t - start) / (down - start));
      const q = u * u * (3 - 2 * u);
      const arc = Math.sin(u * Math.PI);
      const dx = stroke.entry.x - from.x;
      return {
        x: from.x + dx * q,
        y: from.y + (stroke.entry.y - from.y) * q - Math.min(10, distance * 0.14) * arc,
        turn: Math.sign(dx) * 8 * arc,
        scale: 0.88 + arc * 0.1,
        opacity: index ? 1 : unit(u * 2.6),
      };
    }
    const p = unit((t - down) / (end - down));
    const { x, y } = stroke.advance(p);
    return { x, y, turn: 0, scale: 0.88 - Math.sin(p * Math.PI) * 0.07, opacity: 1 };
  }
  return { duration: total, at };
}
