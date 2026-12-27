import type { Proposal, ProposalStep } from "./assistant";
import { canJoin, drawable, maxPens, type Drawing, type Stroke } from "./inkSchedule.ts";

type InkElement = HTMLElement | SVGElement;

function line(element: InkElement): Stroke {
  const rect = element.getBoundingClientRect();
  const under = element.hasAttribute("data-note-line");
  const entry = { x: rect.left, y: rect.top + rect.height * (under ? 0.75 : 0.55) };
  return {
    entry,
    exit: { x: rect.right, y: entry.y },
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

let maskIndex = 0;

/** 只在当前笔下生成一个局部遮罩，沿透明中心线显露最终的压感轮廓。 */
function brush(path: SVGGeometryElement) {
  const width = Number(path.dataset.nib);
  const face = path.nextElementSibling;
  const svg = path.ownerSVGElement;
  if (!width || !svg || !(face instanceof SVGPathElement)) return;
  const ns = "http://www.w3.org/2000/svg";
  const mask = document.createElementNS(ns, "mask");
  const track = document.createElementNS(ns, "path");
  const bounds = path.getBBox();
  const pad = width * 2;
  mask.id = "ink-progress-" + ++maskIndex;
  mask.setAttribute("maskUnits", "userSpaceOnUse");
  mask.setAttribute("x", String(bounds.x - pad));
  mask.setAttribute("y", String(bounds.y - pad));
  mask.setAttribute("width", String(bounds.width + pad * 2));
  mask.setAttribute("height", String(bounds.height + pad * 2));
  track.setAttribute("d", path.getAttribute("d")!);
  track.setAttribute("stroke", "white");
  track.setAttribute("fill", "none");
  track.setAttribute("stroke-width", String(width * 2.25));
  track.setAttribute("stroke-linecap", "round");
  track.setAttribute("stroke-linejoin", "round");
  mask.append(track);
  const detach = () => {
    face.removeAttribute("mask");
    mask.remove();
  };
  return {
    track,
    reveal(p: number) {
      face.style.visibility = "visible";
      if (p >= 1) detach();
      else if (!mask.parentNode) {
        svg.append(mask);
        face.setAttribute("mask", "url(#" + mask.id + ")");
      }
    },
    clear() {
      detach();
      face.style.removeProperty("visibility");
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
  const nib = brush(path);
  const track = nib?.track ?? path;
  const travel = length * Math.hypot(matrix.a, matrix.b);
  const size =
    !nib && getComputedStyle(path).vectorEffect === "non-scaling-stroke" ? travel : length;
  return {
    entry: samples[0],
    exit: samples[count],
    length: travel,
    advance(p) {
      track.style.visibility = "visible";
      track.style.strokeDasharray = String(size + 1);
      track.style.strokeDashoffset = String(size + 1 - p * size);
      nib?.reveal(p);
      const a = Math.min(count - 1, Math.floor(p * count));
      const t = p * count - a;
      return {
        x: samples[a].x * (1 - t) + samples[a + 1].x * t,
        y: samples[a].y * (1 - t) + samples[a + 1].y * t,
      };
    },
    restore() {
      for (const key of ["visibility", "stroke-dasharray", "stroke-dashoffset"])
        track.style.removeProperty(key);
      nib?.clear();
    },
  };
}

function inkPlayback(pending: Map<string, InkElement[]>, step: ProposalStep) {
  const strokes: Stroke[] = [];
  for (const id of step.ids) {
    for (const el of pending.get(id) ?? []) {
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

/** 只将相邻、独立、同页的新图放在一起。若有一个目标尚未挂载，保持原始次序。 */
export function inkBatch(root: HTMLElement | null, plan: Proposal, start: number) {
  const step = plan.steps[start];
  if (!root || !step.page || step.operation === "reply") return [];
  const pending = new Map<string, InkElement[]>();
  for (const el of root.querySelectorAll<InkElement>('[data-pending="true"] [data-mark]')) {
    const id = el.dataset.mark!;
    const items = pending.get(id);
    if (items) items.push(el);
    else pending.set(id, [el]);
  }
  const first = inkPlayback(pending, step);
  if (!first) return [];
  const batch = [first];
  if (!drawable(plan.steps[start]) || plan.content?.kind !== "notes" || !plan.steps[start + 1])
    return batch;
  const bounds = root.getBoundingClientRect();
  const view = {
    left: Math.max(0, bounds.left) + 8,
    right: Math.min(innerWidth, bounds.right) - 8,
    top: Math.max(0, bounds.top) + 56,
    bottom: Math.min(innerHeight, bounds.bottom) - 96,
  };
  const members = new Map(plan.content.items.map((mark) => [mark.id, mark.group_id]));
  const running: Drawing[] = [];
  for (const step of plan.steps.slice(start, start + maxPens)) {
    if (!step.page || !drawable(step) || !step.ids.length) break;
    const keys = new Set<string>();
    const area = { left: Infinity, right: -Infinity, top: Infinity, bottom: -Infinity };
    for (const id of step.ids) {
      const items = pending.get(id);
      if (!items || !members.has(id)) return batch;
      const group = members.get(id);
      keys.add(id);
      if (group) keys.add(group);
      for (const item of items) {
        const box = item.getBoundingClientRect();
        if (!box.width && !box.height) return batch;
        area.left = Math.min(area.left, box.left);
        area.right = Math.max(area.right, box.right);
        area.top = Math.min(area.top, box.top);
        area.bottom = Math.max(area.bottom, box.bottom);
      }
    }
    const candidate = { area, keys, page: step.page };
    if (!canJoin(running, candidate, view)) break;
    if (running.length) {
      const next = inkPlayback(pending, step);
      if (!next) break;
      batch.push(next);
    }
    running.push(candidate);
  }
  return batch;
}
