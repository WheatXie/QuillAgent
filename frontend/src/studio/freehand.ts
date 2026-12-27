import { getStroke } from "perfect-freehand";
import { extendStroke } from "./coordinates.ts";
import type { Mark, Point } from "./protocol";
import type { PenStyle, Sheet } from "./nib";

type Contact = Pick<PointerEvent, "pointerType" | "pressure" | "timeStamp">;
type Sample = [number, number, number];
type Trail = Pick<Mark, "points" | "pressures">;
const clamp = (n: number, lo: number, hi: number) => Math.min(hi, Math.max(lo, n));
const distance = (a: number[], b: number[], sheet: Sheet) =>
  Math.hypot((a[0] - b[0]) * sheet.width, (a[1] - b[1]) * sheet.height);
const mix = (a: Sample, b: Sample, t: number): Sample => [
  a[0] + (b[0] - a[0]) * t,
  a[1] + (b[1] - a[1]) * t,
  a[2] + (b[2] - a[2]) * t,
];
const quantize = (pressure: number) => Math.round(clamp(pressure, 0, 1) * 1000) / 1000;

/** 触笔取硬件压力；鼠标按原纸上的速度估算，按时间滤波以适配不同事件频率。 */
export function pressureAt(contact: Contact, previous = 0.45, travel = 0, elapsed = 0) {
  if (contact.pointerType === "pen") return contact.pressure > 0 ? contact.pressure : previous;
  if (elapsed <= 0) return previous;
  const speed = travel / Math.min(elapsed, 60);
  const desired = 0.2 + 0.6 / (1 + (speed / 0.65) ** 1.5);
  return previous + (desired - previous) * (1 - Math.exp(-elapsed / 22));
}

/** 轨迹和笔压用同一组抽稀索引，合并事件末尾重复的落点只留一个。 */
export function recordSample(
  trail: Trail,
  point: Point,
  event: Contact,
  lastTime: number,
  paper: Sheet,
) {
  const delta = distance(trail.points.at(-1)!, point, paper);
  if (delta < 0.01) return lastTime;
  if (trail.pressures) {
    const p = pressureAt(event, trail.pressures.at(-1), delta, event.timeStamp - lastTime);
    trail.pressures = extendStroke(trail.pressures, p);
  }
  trail.points = extendStroke(trail.points, point);
  return event.timeStamp;
}

function smooth(samples: Sample[], paper: Sheet, style: PenStyle) {
  if (samples.length < 3) return samples;
  const knots: Sample[] = [samples[0]];
  const min = style === "hand" ? 1.7 : 0.55;
  for (const p of samples.slice(1, -1)) {
    if (distance(knots.at(-1)!, p, paper) >= min) knots.push(p);
  }
  const end = samples.at(-1)!;
  if (knots.length > 1 && distance(knots.at(-1)!, end, paper) < min * 0.5) knots.pop();
  knots.push(end);
  if (knots.length === 2) return knots;
  const out = [knots[0]];
  let prev = knots[0];
  for (let i = 1; i < knots.length - 1; i++) {
    const b = knots[i];
    const next = i === knots.length - 2 ? end : mix(b, knots[i + 1], 0.5);
    const len = distance(prev, b, paper) + distance(b, next, paper);
    const count = clamp(Math.ceil(len / 2), 2, 18);
    for (let k = 1; k <= count; k++) {
      const t = k / count;
      out.push(mix(mix(prev, b, t), mix(b, next, t), t));
    }
    prev = next;
  }
  out[out.length - 1] = end;
  if (out.length <= 2048) return out;
  return Array.from({ length: 2048 }, (_, i) => out[Math.round((i * (out.length - 1)) / 2047)]);
}

/** 先消除折角，再同步插值压力。预览与保存走同一条路径，保留首尾落点。 */
export function smoothStroke(trail: Trail, paper: Sheet, style: PenStyle = "hand"): Trail {
  const samples = trail.points.map<Sample>(([x, y], i) => [x, y, trail.pressures?.[i] ?? 0.5]);
  const result = smooth(samples, paper, style);
  const points = result.map<Point>(([x, y]) => [x, y]);
  if (!trail.pressures) return { points };
  return { points, pressures: result.map((sample) => quantize(sample[2])) };
}

export function soften(points: Point[], paper: Sheet, style: PenStyle = "hand") {
  return smoothStroke({ points }, paper, style).points;
}

const pair = (x: number, y: number) => Math.round(x * 100) / 100 + " " + Math.round(y * 100) / 100;
const halfway = (a: number[], b: number[]) => pair((a[0] + b[0]) / 2, (a[1] + b[1]) / 2);

function contour(vertices: number[][]) {
  if (vertices.length < 3) return "";
  const path = ["M", halfway(vertices.at(-1)!, vertices[0]), "Q"];
  vertices.forEach((p, i) => {
    path.push(pair(p[0], p[1]), halfway(p, vertices[(i + 1) % vertices.length]));
  });
  return path.join(" ") + " Z";
}

/** 旧稿和助手手绘没有传感器读数，按局部点距与笔锋角度还原轻重。 */
export function outline(points: Point[], width: number, pressures?: number[] | null) {
  if (points.length < 2) return "";
  const distances = [0];
  for (let i = 1; i < points.length; i++) {
    const [x, y] = points[i];
    distances.push(distances[i - 1] + Math.hypot(x - points[i - 1][0], y - points[i - 1][1]));
  }
  const total = distances.at(-1)!;
  if (total < 3) return "";
  const average = total / (points.length - 1);
  const [ex, ey] = points.at(-1)!;
  const closed = Math.hypot(ex - points[0][0], ey - points[0][1]) < width * 1.25;
  const samples = points.map<Sample>(([x, y], i) => {
    const a = Math.max(0, i - 2);
    const b = Math.min(points.length - 1, i + 2);
    const pace = (distances[b] - distances[a]) / ((b - a) * average);
    const angle = Math.atan2(points[b][1] - points[a][1], points[b][0] - points[a][0]);
    const force =
      pressures?.[i] ?? clamp(0.54 - 0.18 * (pace - 1) + 0.12 * Math.sin(2 * angle), 0.27, 0.78);
    const taper = closed
      ? 1
      : 1 -
        0.28 * Math.exp(-distances[i] / (width * 2.8)) -
        0.52 * Math.exp(-(total - distances[i]) / (width * 3.1));
    return [x, y, force * taper];
  });
  // 两点输入时库会自行插点却丢弃压力，先保留中间的笔压过渡。
  if (samples.length === 2) samples.splice(1, 0, mix(samples[0], samples[1], 0.5));
  return contour(
    getStroke(samples, {
      size: width,
      thinning: 0.64,
      smoothing: 0.46,
      streamline: 0,
      simulatePressure: false,
      last: true,
    }),
  );
}
