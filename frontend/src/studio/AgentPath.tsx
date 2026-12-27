import { useEffect, useEffectEvent, useState, type RefObject } from "react";
import { animate, motionValue, useReducedMotion } from "motion/react";
import { actionNames, type Proposal, type ProposalStep, stepElement } from "./assistant";
import { inkBatch } from "./inkPlayback";
import { drawable, maxPens, scheduleStrokes, timeForBatch } from "./inkSchedule";
import { AgentCursor, type CursorMotion } from "./AgentCursor";

function createCursor(): CursorMotion {
  return {
    x: motionValue(0),
    y: motionValue(0),
    turn: motionValue(0),
    opacity: motionValue(0),
    scale: motionValue(1),
  };
}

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
  parallel: number;
  land: (index: number, arriving?: boolean, parallel?: number) => void;
  inspect: (index: number) => void;
}

/** 指针只指向已核对的目标。找不到 DOM 落点时省略这一段移动。 */
export function AgentPath({ root, plan, current, parallel, land, inspect }: Props) {
  const [pens] = useState(() => Array.from({ length: maxPens }, createCursor));
  const { x, y, turn, scale, opacity } = pens[0];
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
    async function approach(tx: number, ty: number) {
      const sx = x.get(),
        sy = y.get();
      const d = Math.hypot(tx - sx, ty - sy);
      const bend = Math.min(d * 0.16, 60);
      await glide(Math.min(690, 335 + d * 0.45), (v) => {
        const arc = Math.sin(v * Math.PI);
        x.set(sx + (tx - sx) * v + Math.sign(ty - sy) * arc * bend * 0.46);
        y.set(sy + (ty - sy) * v - arc * bend);
        opacity.set(Math.min(1, v * 4) + opacity.get() * (1 - Math.min(1, v * 4)));
        turn.set(Math.sign(tx - sx) * 11 * arc);
      });
    }
    async function trace(index: number, batch: ReturnType<typeof inkBatch>, limit: number) {
      const clear = () => batch.forEach((drawing) => drawing.clear());
      signal.addEventListener("abort", clear, { once: true });
      try {
        const tracks = batch.map((drawing) => scheduleStrokes(drawing.strokes, limit));
        const duration = Math.max(...tracks.map((track) => track.duration));
        if (batch.length > 1) show(index, true, batch.length);
        await glide(
          duration,
          (p) => {
            if (signal.aborted) return;
            tracks.forEach((track, lane) => {
              const pos = track.at(p * duration);
              const pen = pens[lane];
              pen.x.set(pos.x);
              pen.y.set(pos.y);
              pen.scale.set(pos.scale);
              pen.turn.set(pos.turn);
              pen.opacity.set(pos.opacity);
            });
          },
          true,
        );
        if (!signal.aborted) {
          show(index + batch.length - 1);
          await frame();
        }
        return duration;
      } finally {
        clear();
        signal.removeEventListener("abort", clear);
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
      let spent = 0;
      for (let i = 0; i < plan.steps.length; i++) {
        const step = plan.steps[i];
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
        const batch = inkBatch(root.current, plan, i);
        if (batch.length) {
          const left = plan.steps.slice(i).filter(drawable).length;
          const limit = drawable(step) ? timeForBatch(left, batch.length, spent) : 1900;
          const duration = await trace(i, batch, limit);
          if (drawable(step)) spent += duration;
          i += batch.length - 1;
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
  }, [plan, reduced, root, x, y, turn, scale, opacity, pens]);
  return (
    <>
      {pens.slice(0, parallel).map((pen, lane) => {
        const action = plan.steps[current + lane]?.operation;
        const label = parallel > 1 || !action || action === "illustrate" ? "" : actionNames[action];
        return <AgentCursor key={lane} pen={pen} lane={lane} label={label} />;
      })}
    </>
  );
}
