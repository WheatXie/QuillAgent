import type { ProposalStep } from "./assistant";

interface Point {
  x: number;
  y: number;
}
interface Stroke {
  entry: Point;
  length: number;
  advance: (ratio: number) => Point;
  restore: () => void;
}
type InkElement = HTMLElement | SVGElement;

function line(element: InkElement): Stroke {
  const rect = element.getBoundingClientRect();
  const under = element.hasAttribute("data-note-line");
  const entry = { x: rect.left, y: rect.top + rect.height * (under ? 0.75 : 0.55) };
  return {
    entry,
    length: Math.max(rect.width, 60),
    advance(progress) {
      element.style.visibility = "visible";
      element.style.clipPath = "inset(0 " + (1 - progress) * 100 + "% 0 0)";
      return { x: entry.x + rect.width * progress, y: entry.y };
    },
    restore() {
      element.style.removeProperty("visibility");
      element.style.removeProperty("clip-path");
    },
  };
}

/** 取真实曲线与当前缩放、旋转矩阵。每帧沿已采样的笔画行走，避免反复测量页面。 */
function vector(path: SVGGeometryElement): Stroke | null {
  const matrix = path.getScreenCTM();
  const length = path.getTotalLength();
  if (!matrix || length < 1) return null;
  const count = Math.min(120, Math.max(8, Math.ceil(length / 3)));
  const samples = Array.from({ length: count + 1 }, (_, i) =>
    path.getPointAtLength((length * i) / count).matrixTransform(matrix),
  );
  // 自由笔由透明骨架和变宽轮廓组成，先沿骨架走，再交还最终的轮廓。
  const skeleton = path.getAttribute("stroke") === "transparent";
  const travel = length * Math.hypot(matrix.a, matrix.b);
  const size = getComputedStyle(path).vectorEffect === "non-scaling-stroke" ? travel : length;
  return {
    entry: samples[0],
    length: travel,
    advance(p) {
      path.style.visibility = "visible";
      if (skeleton) path.style.stroke = "currentColor";
      path.style.strokeDasharray = String(size + 1);
      path.style.strokeDashoffset = String((1 - p) * (size + 1));
      const a = Math.min(count - 1, Math.floor(p * count));
      const t = p * count - a;
      return {
        x: samples[a].x * (1 - t) + samples[a + 1].x * t,
        y: samples[a].y * (1 - t) + samples[a + 1].y * t,
      };
    },
    restore() {
      for (const key of ["visibility", "stroke-dasharray", "stroke-dashoffset"])
        path.style.removeProperty(key);
      if (skeleton) path.style.removeProperty("stroke");
    },
  };
}

export function inkPlayback(root: HTMLElement | null, step: ProposalStep) {
  if (!root || !step.page || step.operation === "reply") return null;
  const strokes: Stroke[] = [];
  for (const id of step.ids) {
    const elements = root.querySelectorAll<InkElement>(
      '[data-pending="true"] [data-mark="' + CSS.escape(id) + '"]',
    );
    for (const el of elements) {
      if (el instanceof SVGGElement) {
        for (const item of el.querySelectorAll<SVGGeometryElement>("path, rect, ellipse")) {
          if (item.getAttribute("stroke") === "none") continue;
          const trace = vector(item);
          if (trace) strokes.push(trace);
        }
      } else if (el.hasAttribute("data-note-line") || !el.closest("svg")) {
        strokes.push(line(el));
      }
    }
  }
  if (!strokes.length) return null;
  return { strokes, clear: () => strokes.forEach((stroke) => stroke.restore()) };
}
