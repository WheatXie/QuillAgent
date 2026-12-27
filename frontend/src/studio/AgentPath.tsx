import { useEffect, useEffectEvent, type RefObject } from "react";
import { animate, motion, useMotionValue, useReducedMotion } from "motion/react";
import { type Proposal, stepElement } from "./assistant";
import { inkPlayback } from "./inkPlayback";
import s from "./AgentStage.module.css";

function frame() {
  return new Promise<void>((resolve) => requestAnimationFrame(() => resolve()));
}

interface Props {
  root: RefObject<HTMLElement | null>;
  plan: Proposal;
  land: (index: number, arriving?: boolean) => void;
  inspect: (index: number) => void;
}

/** 指针只指向已核对的目标。找不到 DOM 落点时省略这一段移动。 */
export function AgentPath({ root, plan, land, inspect }: Props) {
  const x = useMotionValue(0),
    y = useMotionValue(0),
    turn = useMotionValue(0);
  const opacity = useMotionValue(0),
    scale = useMotionValue(1);
  const reduced = useReducedMotion();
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
        const target = stepElement(root.current, step);
        if (!target) {
          opacity.set(0);
          show(i);
          await frame();
          continue;
        }
        const mark = target.getBoundingClientRect();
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
        const rect = target.getBoundingClientRect();
        const drawing = inkPlayback(root.current, step);
        if (drawing) {
          await trace(i, drawing);
          await glide(155, (v) => opacity.set(i === plan.steps.length - 1 ? 1 - v : 1));
          continue;
        }
        const tx = rect.left + Math.min(24, rect.width * 0.25);
        const ty = rect.top + Math.min(24, rect.height * 0.68);
        await approach(tx, ty);
        if (signal.aborted) return;
        await glide(114, (v) => scale.set(1 - 0.2 * v));
        if (signal.aborted) return;
        show(i);
        await frame();
        if (signal.aborted) return;
        const end = stepElement(root.current, step, true)?.getBoundingClientRect();
        const span = end ? Math.min(end.width * 0.82, 400) : 0;
        const dest = end && step.operation !== "layout" ? end.left + span : tx;
        const dy = end && step.operation === "insert_after" ? end.top + 16 : ty;
        await glide(400 + Math.min(span * 0.8, 230), (v) => {
          scale.set(0.8 + 0.2 * Math.min(v * 3, 1) + Math.sin(v * Math.PI) * 0.08);
          x.set(tx + (dest - tx) * v);
          y.set(ty + (dy - ty) * v + Math.sin(v * Math.PI) * 4);
        });
        await glide(195, (v) => opacity.set(i === plan.steps.length - 1 ? 1 - v : 1));
      }
      if (!signal.aborted) finish(0);
    }
    void play().catch(() => {
      if (!signal.aborted) finish(0);
    });
    return () => {
      abort.abort();
      animation?.stop();
    };
  }, [plan, reduced, root, x, y, turn, scale, opacity]);
  return (
    <motion.div className={s.cursor} aria-hidden style={{ x, y, opacity }}>
      <motion.svg
        viewBox="0 0 30 34"
        style={{ rotate: turn, scale, transformOrigin: "3px 3px" }}
        width={28}
        height={32}
      >
        <path
          d="M3.5 2.8Q1 1.5 1.7 4.6l6 24.8q.85 3.1 2.6.35l5.65-10.2q.5-.9 1.6-1.2l9.2-1.8q3.15-.75.55-2.3Z"
          fill="currentColor"
          stroke="white"
          strokeWidth="2"
          strokeLinejoin="round"
        />
      </motion.svg>
      <span>Agent</span>
    </motion.div>
  );
}
