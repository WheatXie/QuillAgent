import { useEffect, useEffectEvent, useRef, type RefObject } from "react";
import {
  animate,
  motion,
  useMotionValue,
  useMotionValueEvent,
  useReducedMotion,
} from "motion/react";
import { actionNames, type Proposal, type ProposalStep, stepElement } from "./assistant";
import { inkPlayback } from "./inkPlayback";
import s from "./AgentStage.module.css";

function frame() {
  return new Promise<void>((resolve) => requestAnimationFrame(() => resolve()));
}

// 从编辑稿的真实文字测量落点。替换后沿用原偏移，避免同一句出现多次时指到别处。
function textRange(target: Element, step: ProposalStep, offset?: number) {
  const text = target.querySelector("[data-text]")?.firstChild;
  if (!(text instanceof Text)) return;
  const range = document.createRange();
  if (step.operation === "replace") {
    const value = offset === undefined ? step.before : step.after;
    const at = offset ?? text.data.indexOf(value);
    if (at < 0 || text.data.slice(at, at + value.length) !== value) return;
    range.setStart(text, at);
    range.setEnd(text, at + value.length);
  } else {
    range.selectNodeContents(text);
  }
  return range;
}

function locate(root: HTMLElement | null, step: ProposalStep, final = false) {
  const target = stepElement(root, step, final);
  if (step.operation !== "layout" || !target) return target;
  if (step.after.startsWith("footer "))
    return target.querySelector("footer") ?? target.lastElementChild;
  return target.querySelector("header") ?? target.firstElementChild;
}

interface Props {
  root: RefObject<HTMLElement | null>;
  plan: Proposal;
  current: number;
  land: (index: number, arriving?: boolean) => void;
  inspect: (index: number) => void;
}

/** 指针只指向已核对的目标。找不到 DOM 落点时省略这一段移动。 */
export function AgentPath({ root, plan, current, land, inspect }: Props) {
  const cursor = useRef<HTMLDivElement>(null);
  const x = useMotionValue(0),
    y = useMotionValue(0),
    turn = useMotionValue(0);
  const opacity = useMotionValue(0),
    scale = useMotionValue(1);
  const reduced = useReducedMotion();
  useMotionValueEvent(x, "change", (value) => {
    const flip = String(value > innerWidth - 116);
    if (cursor.current && cursor.current.dataset.flip !== flip) cursor.current.dataset.flip = flip;
  });
  useMotionValueEvent(y, "change", (value) => {
    const above = String(value > innerHeight - 60);
    if (cursor.current && cursor.current.dataset.above !== above)
      cursor.current.dataset.above = above;
  });
  const show = useEffectEvent(land);
  const finish = useEffectEvent(inspect);
  useEffect(() => {
    const abort = new AbortController();
    const { signal } = abort;
    let animation: ReturnType<typeof animate<number>> | undefined;
    const glide = async (ms: number, update: (v: number) => void, linear = false) => {
      if (signal.aborted) return;
      const handle = animate(0, 1, {
        duration: ms / 1000,
        ease: linear ? "linear" : [0.26, 0.78, 0.22, 1],
        onUpdate: update,
      });
      animation = handle;
      await handle;
    };
    async function approach(tx: number, ty: number, nearby = false) {
      const sx = x.get(),
        sy = y.get();
      const d = Math.hypot(tx - sx, ty - sy);
      const bend = Math.min(d * 0.16, nearby ? 20 : 60);
      await glide(nearby ? Math.min(220, 56 + d * 0.48) : Math.min(690, 335 + d * 0.45), (v) => {
        const arc = Math.sin(v * Math.PI);
        x.set(sx + (tx - sx) * v + Math.sign(ty - sy) * arc * bend * 0.46);
        y.set(sy + (ty - sy) * v - arc * bend);
        opacity.set(Math.min(1, v * 4) + opacity.get() * (1 - Math.min(1, v * 4)));
        turn.set(Math.sign(tx - sx) * 11 * arc);
      });
    }
    async function trace(index: number, drawing: NonNullable<ReturnType<typeof inkPlayback>>) {
      signal.addEventListener("abort", drawing.clear, { once: true });
      try {
        const tempo = Math.min(1, 6 / drawing.strokes.length);
        for (const [part, stroke] of drawing.strokes.entries()) {
          if (signal.aborted) return;
          await approach(stroke.entry.x, stroke.entry.y, part > 0);
          if (!part) await glide(100, (v) => scale.set(1 - 0.16 * v));
          await glide(
            Math.max(60, Math.min(720, 95 + stroke.length * 1.48) * tempo),
            (p) => {
              const pos = stroke.advance(p);
              x.set(pos.x);
              y.set(pos.y);
              scale.set(0.84 + 0.15 * p);
            },
            true,
          );
        }
        if (signal.aborted) return;
        show(index);
        await frame();
      } finally {
        drawing.clear();
        signal.removeEventListener("abort", drawing.clear);
      }
    }
    async function play() {
      await frame();
      if (signal.aborted) return;
      if (reduced) {
        finish(0);
        return;
      }
      const host = root.current?.getBoundingClientRect();
      x.set(host ? host.right - 45 : innerWidth * 0.77);
      y.set(host ? host.top + 72 : innerHeight * 0.22);
      for (const [i, step] of plan.steps.entries()) {
        if (signal.aborted) return;
        show(i, true);
        const target = locate(root.current, step);
        if (!target) {
          opacity.set(0);
          show(i);
          await frame();
          continue;
        }
        const original = textRange(target, step);
        const offset = original?.startOffset;
        const mark = original?.getBoundingClientRect() ?? target.getBoundingClientRect();
        const bounds = root.current?.getBoundingClientRect();
        if (
          !bounds ||
          mark.top < bounds.top + 112 ||
          mark.bottom > bounds.bottom - 110 ||
          mark.left < bounds.left ||
          mark.right > bounds.right
        ) {
          target.scrollIntoView({ block: "center", inline: "nearest", behavior: "instant" });
        }
        await frame();
        if (signal.aborted) return;
        const lines = original?.getClientRects();
        const insert = step.operation === "insert_after";
        const rect = lines?.[insert ? lines.length - 1 : 0] ?? target.getBoundingClientRect();
        const drawing = inkPlayback(root.current, step);
        if (drawing) {
          await trace(i, drawing);
          await glide(155, (v) => opacity.set(i === plan.steps.length - 1 ? 1 - v : 1));
          continue;
        }
        const tx = insert
          ? rect.right
          : rect.left + (original ? 1 : Math.min(24, rect.width * 0.25));
        const ty = rect.top + Math.min(24, rect.height * 0.68);
        if (tx < 0 || tx > innerWidth || ty < 0 || ty > innerHeight) {
          opacity.set(0);
          show(i);
          await frame();
          continue;
        }
        await approach(tx, ty);
        if (signal.aborted) return;
        await glide(114, (v) => scale.set(1 - 0.2 * v));
        if (signal.aborted) return;
        if (original && step.operation === "replace" && CSS.highlights)
          CSS.highlights.set("quill-agent-edit", new Highlight(original));
        show(i);
        await frame();
        if (signal.aborted) return;
        const changed = locate(root.current, step, true);
        const next = changed && textRange(changed, step, offset);
        if (next && CSS.highlights) CSS.highlights.set("quill-agent-edit", new Highlight(next));
        const endLines = next?.getClientRects();
        const end = endLines?.[endLines.length - 1];
        const dest = end ? Math.min(innerWidth - 4, end.right) : tx;
        const dy = end ? Math.min(innerHeight - 8, end.top + end.height * 0.68) : ty;
        const span = Math.hypot(dest - tx, dy - ty);
        await glide(400 + Math.min(span * 0.8, 230), (v) => {
          scale.set(0.8 + 0.2 * Math.min(v * 3, 1) + Math.sin(v * Math.PI) * 0.08);
          x.set(tx + (dest - tx) * v);
          y.set(ty + (dy - ty) * v + Math.sin(v * Math.PI) * 4);
        });
        await glide(195, (v) => opacity.set(i === plan.steps.length - 1 ? 1 - v : 1));
        CSS.highlights?.delete("quill-agent-edit");
      }
      if (!signal.aborted) finish(0);
    }
    void play().catch(() => {
      if (!signal.aborted) finish(0);
    });
    return () => {
      abort.abort();
      animation?.stop();
      CSS.highlights?.delete("quill-agent-edit");
    };
  }, [plan, reduced, root, x, y, turn, scale, opacity]);
  return (
    <motion.div ref={cursor} className={s.cursor} aria-hidden style={{ x, y, opacity }}>
      <motion.svg
        viewBox="0 0 30 34"
        style={{ rotate: turn, scale, transformOrigin: "3px 3px" }}
        width={28}
        height={32}
      >
        <path
          d="M3.5 2.8Q1 1.5 1.7 4.6l6 24.8q.85 3.1 2.6.35l5.65-10.2q.5-.9 1.6-1.2l9.2-1.8q3.15-.75.55-2.3Z"
          fill="currentColor"
          strokeWidth="2"
          strokeLinejoin="round"
        />
      </motion.svg>
      <span>{actionNames[plan.steps[current].operation]}</span>
    </motion.div>
  );
}
