import {
  useEffect,
  useLayoutEffect,
  useRef,
  useEffectEvent,
  useState,
  type RefObject,
} from "react";
import { createPortal } from "react-dom";
import { AnimatePresence, motion, useReducedMotion } from "motion/react";
import { Check, ChevronLeft, ChevronRight, Square, Eye, X, CircleAlert } from "lucide-react";
import { AgentField } from "./AgentField";
import { AgentPath } from "./AgentPath";
import { QuillSpark } from "./AssistantPrompt";
import type { Assistant } from "./useAssistant";
import {
  stepElement,
  actionNames,
  type Stage,
  type Proposal,
  type ProposalStep,
} from "./assistant";
import s from "./AgentStage.module.css";

const names: Record<string, string> = {
  header: "页眉",
  footer: "页脚",
  line_height: "行距",
  spacing: "字距",
  indent: "首行缩进",
  paragraph_gap: "段后距",
  size: "字号",
  numbering: "页码",
  heading_numbers: "标题编号",
  font: "字体",
  paper: "纸张",
  preset: "模板",
  top: "上边距",
  bottom: "下边距",
  left: "左边距",
  right: "右边距",
  True: "开",
  False: "关",
  thesis: "论文",
  journal: "期刊",
  plain: "简洁",
  serif: "宋体",
  sans: "黑体",
  kai: "楷体",
  heading: "标题",
  text: "正文",
  list: "列表",
  title: "题目",
  arrow: "箭头",
  ellipse: "椭圆",
  box: "方框",
  line: "连线",
  pen: "手绘笔迹",
};
function explain(step: ProposalStep, text: string) {
  if (step.operation === "layout" || step.operation === "format")
    return text.replace(/[a-zA-Z_]+/g, (w) => names[w] ?? w);
  return step.operation === "draw" ? (names[text] ?? text) : text;
}

function Review({ state, desk, proposal }: { state: Stage; desk: Assistant; proposal: Proposal }) {
  const total = proposal.steps.length;
  const step = proposal.steps[state.current];
  const saving = state.phase === "accepting";
  const scroll = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    if (scroll.current) scroll.current.scrollTop = 0;
  }, [step]);
  return (
    <>
      <div className={s.heading}>
        <QuillSpark />
        <strong>核对修改</strong>
        <span>{state.title}</span>
        <button
          className={s.plain}
          type="button"
          aria-pressed={!!state.compare}
          onClick={desk.compare}
          disabled={saving}
        >
          <Eye size={15} />
          {state.compare ? "看提议" : "看原稿"}
        </button>
      </div>
      <div className={s.body} ref={scroll}>
        <p>{proposal.summary}</p>
        <section aria-live="polite" aria-label="当前改动">
          <div className={s.pager}>
            <span>{actionNames[step.operation]}</span>
            <button
              type="button"
              disabled={saving || state.current === 0}
              aria-label="上一处改动"
              onClick={() => desk.inspect(state.current - 1)}
            >
              <ChevronLeft />
            </button>
            <span>
              {state.current + 1} / {total}
            </span>
            <button
              type="button"
              disabled={saving || state.current + 1 === total}
              aria-label="下一处改动"
              onClick={() => desk.inspect(state.current + 1)}
            >
              <ChevronRight />
            </button>
          </div>
          {step.before && <blockquote>{explain(step, step.before)}</blockquote>}
          {step.after && <p className={s.after}>{explain(step, step.after)}</p>}
        </section>
        <small>
          {proposal.model}
          {proposal.vision ? " · 已附原页图像" : ""}
          {proposal.skills.map((v) => " · @" + v).join("")}
        </small>
        {!!proposal.skipped.length && <small>本轮未载入 {proposal.skipped.join("、")}</small>}
      </div>
      <footer>
        <button type="button" className={s.plain} onClick={desk.close} disabled={saving}>
          <X size={15} />
          放弃
        </button>
        <button
          type="button"
          className={s.save}
          onClick={desk.accept}
          disabled={saving || state.compare}
        >
          <Check size={15} />
          {saving ? "正在写入" : total > 1 ? "采纳全部 " + total + " 处" : "采纳修改"}
        </button>
      </footer>
    </>
  );
}
const status = {
  base: "保存最近的修改",
  planning: "Agent 正在阅读",
  playing: "正在本机演示",
  accepting: "正在写入副本",
  review: "核对修改",
  message: "未写入",
};

function Elapsed() {
  const [seconds, setSeconds] = useState(0);
  useEffect(() => {
    const from = performance.now();
    const tick = window.setInterval(
      () => setSeconds(Math.floor((performance.now() - from) / 1000)),
      1000,
    );
    return () => window.clearInterval(tick);
  }, []);
  return (
    <span className={s.elapsed} role="timer" aria-live="off">
      已等待 {seconds} 秒
    </span>
  );
}

function StageStatus({ state }: { state: Stage }) {
  const { phase, proposal, current, parallel = 1, illustration } = state;
  const composing = phase === "planning" && illustration;
  let detail = state.title;
  if (phase === "playing" && proposal) {
    const action =
      parallel > 1
        ? `同时绘制 ${parallel} 处 · ${current + 1}–${current + parallel}`
        : `${actionNames[proposal.steps[current].operation]} · ${current + 1}`;
    detail = `${action} / ${proposal.steps.length}`;
  }
  return (
    <div className={s.status}>
      <strong role="status">{composing ? "正在等待模型构图" : status[phase]}</strong>
      <span>
        {detail}
        {phase === "planning" && (
          <>
            {" "}
            · <Elapsed />
          </>
        )}
      </span>
    </div>
  );
}

export function AgentStage({
  desk,
  root,
  state,
}: {
  desk: Assistant;
  root: RefObject<HTMLElement | null>;
  state: Stage;
}) {
  const panel = useRef<HTMLDialogElement>(null);
  const dock = useRef<HTMLDivElement>(null);
  const reduce = useReducedMotion();
  const { phase, proposal, current, expires, parallel = 1 } = state;
  const reviewing = phase === "review";
  const working = phase === "base" || phase === "planning" || phase === "playing";
  const expire = useEffectEvent(desk.expire);
  useLayoutEffect(() => {
    const node = panel.current;
    if (!node) return;
    node.showModal();
    return () => node.close();
  }, []);
  useEffect(() => {
    if (!expires) return;
    const timeout = setTimeout(() => expire(), Math.max(1, expires - Date.now()));
    return () => clearTimeout(timeout);
  }, [expires]);
  useLayoutEffect(() => {
    const card = dock.current;
    if (!card) return;
    if (!card.contains(document.activeElement))
      card.querySelector<HTMLButtonElement>("button:enabled")?.focus({ preventScroll: true });
    if (!reviewing || !proposal) return;
    const step = proposal.steps[current];
    const target =
      stepElement(root.current, step, !state.compare) ?? stepElement(root.current, step);
    if (!target) return;
    function position() {
      if (!target || !card) return;
      target.scrollIntoView({ block: "center", inline: "nearest", behavior: "instant" });
      const rect = target.getBoundingClientRect();
      card.dataset.side = rect.left + rect.width / 2 > innerWidth * 0.52 ? "left" : "right";
    }
    position();
    target.setAttribute("data-agent-focus", "true");
    window.addEventListener("resize", position);
    return () => {
      target.removeAttribute("data-agent-focus");
      window.removeEventListener("resize", position);
    };
  }, [root, proposal, current, reviewing, phase, state.compare]);
  return createPortal(
    <dialog
      className={s.stage}
      aria-label="Agent 操作"
      ref={panel}
      data-working={working}
      onCancel={(event) => {
        event.preventDefault();
        desk.close();
      }}
      onKeyDown={(e) => {
        e.stopPropagation();
        if (working && e.key === "Tab" && dock.current) {
          e.preventDefault();
          const actions = Array.from(
            dock.current.querySelectorAll<HTMLButtonElement>("button:enabled"),
          );
          const i = actions.findIndex((button) => button === document.activeElement);
          const next = (i + (e.shiftKey ? -1 : 1) + actions.length) % actions.length;
          actions[next]?.focus({ preventScroll: true });
        }
        if (phase === "playing" && e.key === "End") {
          e.preventDefault();
          desk.inspect(0);
        }
        if ((e.ctrlKey || e.metaKey) && ["s", "z", "y"].includes(e.key.toLowerCase()))
          e.preventDefault();
      }}
    >
      <AnimatePresence>{working && <AgentField />}</AnimatePresence>
      {phase === "playing" && proposal && (
        <AgentPath
          root={root}
          plan={proposal}
          current={current}
          parallel={parallel}
          land={desk.land}
          inspect={desk.inspect}
        />
      )}
      <motion.div
        ref={dock}
        className={reviewing ? s.review : phase === "message" ? s.report : s.dock}
        initial={reduce ? false : { opacity: 0, y: 10, scale: 0.97 }}
        animate={{ opacity: 1, y: 0, scale: 1 }}
        transition={{ type: "spring", stiffness: 370, damping: 32 }}
      >
        {phase === "message" ? (
          <>
            <div className={s.heading}>
              <CircleAlert size={17} />
              <strong>{state.title}</strong>
            </div>
            <p role="status">{state.message}</p>
            <footer>
              <button type="button" onClick={desk.close} className={s.plain}>
                知道了
              </button>
            </footer>
          </>
        ) : reviewing && proposal ? (
          <Review state={state} desk={desk} proposal={proposal} />
        ) : (
          <>
            <div className={s.indicator}>
              <QuillSpark />
            </div>
            <StageStatus state={state} />
            {working && (
              <button
                type="button"
                className={s.stop}
                onClick={desk.close}
                aria-keyshortcuts="Escape"
              >
                <Square size={11} fill="currentColor" />
                停止
                <kbd aria-hidden>Esc</kbd>
              </button>
            )}
            {phase === "playing" && (
              <button
                type="button"
                className={s.skip}
                onClick={() => desk.inspect(0)}
                aria-keyshortcuts="End"
                title="跳至审阅（End）"
              >
                跳至审阅
                <ChevronRight size={15} />
              </button>
            )}
          </>
        )}
      </motion.div>
    </dialog>,
    document.body,
  );
}
