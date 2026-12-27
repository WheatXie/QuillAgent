import { useEffect, useRef, useState, type CSSProperties } from "react";
import {
  AlertCircle,
  Check,
  CircleDashed,
  CornerDownRight,
  Pause,
  ShieldQuestion,
  X,
} from "lucide-react";
import { durationLabel, explainStatus, laneOrder, type RunStep } from "@/shell/runTrace";
import s from "./agent-timeline.module.css";

// 从本地 Arc agent-timeline 裁出真实时间轴、等待纹理和交接路径。
// 窄栏里一行对应一个步骤，整行可点，毫秒级步骤也有足够的命中面积。
interface TimelineProps {
  steps: RunStep[];
  duration: number | null;
  active?: RunStep;
  failed?: RunStep;
  longest?: RunStep;
  stopped?: RunStep;
}

const shortTime = (ms: number) =>
  ms < 1000
    ? Math.round(ms) + "ms"
    : ms < 60000
      ? (ms / 1000).toFixed(1) + "s"
      : Math.floor(ms / 60000) + "m " + Math.floor((ms / 1000) % 60) + "s";

function stateOf(step: RunStep) {
  if (step.kind === "approval" && step.status === "running") return "等待确认";
  if (step.kind === "approval" && step.status === "completed") return "已批准";
  return explainStatus(step.status, null);
}

function Mark({ step }: { step: RunStep }) {
  const Icon =
    step.status === "running"
      ? step.kind === "approval"
        ? ShieldQuestion
        : CircleDashed
      : step.status === "completed"
        ? Check
        : step.status === "failed" ||
            step.status === "disconnected" ||
            step.status === "interrupted"
          ? AlertCircle
          : step.status === "paused"
            ? Pause
            : X;
  return <Icon size={13} aria-hidden />;
}

export function AgentTimeline({
  steps,
  duration,
  active,
  failed,
  longest,
  stopped,
}: TimelineProps) {
  const [pinned, pin] = useState<string>();
  const [hovered, hover] = useState<string>();
  const list = useRef<HTMLDivElement>(null);
  const selected = steps.find((step) => step.id === (hovered ?? pinned));
  const focus = selected ?? active ?? stopped ?? failed ?? longest;
  const path = new Set(focus?.parents);
  const hint = active ?? stopped ?? failed ?? longest;
  const hintTitle = active
    ? active.kind === "approval"
      ? "等待确认"
      : "进行中"
    : stopped
      ? "停在"
      : failed
        ? "最近失败"
        : "最耗时";
  const scale = Math.max(
    1,
    duration ?? 0,
    ...steps.map((step) => (step.start ?? 0) + (step.duration ?? 0)),
  );
  const timed = duration !== null && steps.some((step) => step.start !== null);
  const hot = pinned ?? active?.id ?? stopped?.id ?? failed?.id;

  function showHot() {
    const host = list.current;
    const button = host?.querySelector<HTMLElement>("[data-hot]");
    if (!host || !button) return;
    const box = button.getBoundingClientRect();
    const view = host.getBoundingClientRect();
    if (box.top < view.top || box.bottom > view.bottom)
      host.scrollTop += box.top - view.top - (view.height - box.height) / 2;
  }
  useEffect(showHot, [hot]);

  return (
    <div
      className={s.root}
      data-timed={timed || undefined}
      style={{ "--axis": scale } as CSSProperties}
    >
      {hint && (
        <button
          type="button"
          className={s.hint}
          data-status={hint.status}
          aria-pressed={pinned === hint.id}
          onClick={() => {
            pin(pinned === hint.id ? undefined : hint.id);
            if (hint.id === hot) showHot();
          }}
        >
          {hintTitle} · {hint.label}
          {hint.duration !== null && " · " + durationLabel(hint.duration)}
        </button>
      )}
      <div className={s.scroller} ref={list}>
        <ol className={s.lanes} aria-label="研究步骤" onMouseLeave={() => hover(undefined)}>
          {laneOrder(steps).map((step) => {
            const status = stateOf(step);
            const label =
              step.duration === null ? status : status + " · " + durationLabel(step.duration);
            const linked = path.has(step.id) || step.parents.includes(focus?.id ?? "");
            const depth = Math.min(step.parents.length, 2);
            const kind =
              step.kind === "tool" ? "tool" : step.kind === "approval" ? "waiting" : "thinking";
            return (
              <li
                key={step.id}
                data-status={step.status}
                data-kind={kind}
                data-child={depth || undefined}
              >
                <button
                  type="button"
                  className={s.lane}
                  aria-label={[
                    ...step.parents.map((id) => steps.find((item) => item.id === id)?.label),
                    step.label,
                    label,
                  ].join("，")}
                  aria-pressed={pinned === step.id}
                  data-hot={step.id === hot || undefined}
                  data-linked={linked || undefined}
                  data-selected={selected?.id === step.id || undefined}
                  onPointerEnter={(e) => {
                    if (e.pointerType === "mouse") hover(step.id);
                  }}
                  onPointerLeave={() => hover(undefined)}
                  onFocus={(e) => {
                    if (e.currentTarget.matches(":focus-visible")) hover(step.id);
                  }}
                  onBlur={() => hover(undefined)}
                  onClick={() => pin(pinned === step.id ? undefined : step.id)}
                  onKeyDown={(e) => {
                    if (e.key === "Escape") {
                      pin(undefined);
                      hover(undefined);
                    }
                  }}
                >
                  <span className={s.label}>
                    <span className={s.name}>
                      {depth > 0 && <CornerDownRight className={s.branch} size={12} aria-hidden />}
                      <span title={step.label}>{step.label}</span>
                    </span>
                    <span className={s.meta}>
                      <Mark step={step} />
                      {status}
                      {step.duration !== null && <span>{shortTime(step.duration)}</span>}
                    </span>
                  </span>
                  {timed && (
                    <span className={s.track} aria-hidden>
                      {step.start !== null && step.duration !== null && (
                        <span
                          className={s.span}
                          data-state={step.status === "running" ? "active" : "done"}
                          style={{ "--s": step.start, "--d": step.duration } as CSSProperties}
                        />
                      )}
                    </span>
                  )}
                </button>
              </li>
            );
          })}
        </ol>
      </div>
      {timed && (
        <div className={s.axis} aria-hidden>
          <span>0</span>
          <span>{shortTime(scale / 2)}</span>
          <span>{shortTime(scale)}</span>
        </div>
      )}
      {focus && (
        <div className={s.detail} data-status={focus.status}>
          <strong>
            {[
              ...focus.parents.map((id) => steps.find((step) => step.id === id)?.label),
              focus.label,
            ].join(" › ")}
          </strong>
          <span>
            {focus.reason ? explainStatus(focus.status, focus.reason) : stateOf(focus)}
            {focus.start !== null && " · 开始于 " + durationLabel(focus.start)}
            {focus.duration !== null && " · 耗时 " + durationLabel(focus.duration)}
            {focus.tokens != null && " · " + focus.tokens + " tokens"}
          </span>
          {focus.citationSummary && <span>{focus.citationSummary}</span>}
          {selected?.quantitySummary && <span>{selected.quantitySummary}</span>}
        </div>
      )}
    </div>
  );
}
