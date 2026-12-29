import { useEffect, useRef, useState, type CSSProperties, type KeyboardEvent } from "react";
import {
  AlertCircle,
  Check,
  CircleDashed,
  CornerDownRight,
  Pause,
  ShieldQuestion,
  X,
} from "lucide-react";
import { shortDuration, type TimelineStep } from "@/shell/timelineModel";
import s from "./agent-timeline.module.css";

interface AgentTimelineProps {
  steps: readonly TimelineStep[];
  duration: number | null;
  selectedStep?: TimelineStep | undefined;
  onSelect: (stepId: string, toggle?: boolean) => void;
}

function Mark({ step }: { step: TimelineStep }) {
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
            : step.status === "cancelled"
              ? X
              : CircleDashed;
  return <Icon size={13} aria-hidden />;
}

export function AgentTimeline({ steps, duration, selectedStep, onSelect }: AgentTimelineProps) {
  const [hovered, setHovered] = useState<string>();
  const buttons = useRef<Map<string, HTMLButtonElement>>(new Map());
  const pointerDown = useRef(false);
  const keyNav = useRef(false);
  const selectedId = selectedStep?.id;

  useEffect(() => {
    if (!selectedId) return;
    const align = () => buttons.current.get(selectedId)?.scrollIntoView?.({ block: "nearest" });
    align();
    window.addEventListener("resize", align);
    return () => window.removeEventListener("resize", align);
  }, [selectedId]);

  if (steps.length === 0) return null;

  const anchor = (hovered ? steps.find((step) => step.id === hovered) : undefined) ?? selectedStep;
  const path = new Set(anchor?.parents);
  const labels = new Map(steps.map((step) => [step.id, step.label]));
  const scale = Math.max(
    1,
    duration ?? 0,
    ...steps.map((step) => (step.start ?? 0) + (step.duration ?? 0)),
  );
  const timed = duration !== null && steps.some((step) => step.start !== null);

  function handleKeyDown(event: KeyboardEvent<HTMLButtonElement>, index: number) {
    const next =
      event.key === "ArrowDown"
        ? (index + 1) % steps.length
        : event.key === "ArrowUp"
          ? (index - 1 + steps.length) % steps.length
          : event.key === "Home"
            ? 0
            : event.key === "End"
              ? steps.length - 1
              : -1;
    const target = next === -1 ? undefined : steps[next];
    if (!target) return;
    event.preventDefault();
    const node = buttons.current.get(target.id);
    if (node) {
      keyNav.current = true;
      node.focus();
      keyNav.current = false;
      node.scrollIntoView?.({ block: "nearest" });
    }
    onSelect(target.id, false);
  }

  return (
    <div
      className={s.root}
      data-timed={timed || undefined}
      style={{ "--axis": scale } as CSSProperties}
    >
      <ol className={s.lanes} aria-label="逐步执行过程" onMouseLeave={() => setHovered(undefined)}>
        {steps.map((step, index) => {
          const isSelected = selectedId === step.id;
          const linked = Boolean(anchor && (path.has(step.id) || step.parents.includes(anchor.id)));
          const depth = Math.min(step.parents.length, 2);
          const kind =
            step.kind === "tool" ? "tool" : step.kind === "approval" ? "waiting" : "thinking";
          const ariaLabel = [
            ...step.parents.map((id) => labels.get(id)),
            step.label,
            step.duration === null
              ? step.statusLabel
              : `${step.statusLabel} · ${shortDuration(step.duration)}`,
          ]
            .filter(Boolean)
            .join("，");
          return (
            <li
              key={step.id}
              data-status={step.status}
              data-kind={kind}
              data-child={depth || undefined}
            >
              <button
                ref={(node) => {
                  if (node) buttons.current.set(step.id, node);
                  else buttons.current.delete(step.id);
                }}
                type="button"
                className={s.lane}
                aria-label={ariaLabel}
                aria-pressed={isSelected}
                data-hot={isSelected || undefined}
                data-linked={linked || undefined}
                data-selected={isSelected || undefined}
                onPointerDown={() => {
                  pointerDown.current = true;
                }}
                onPointerCancel={() => {
                  pointerDown.current = false;
                }}
                onPointerEnter={(e) => {
                  if (e.pointerType === "mouse") setHovered(step.id);
                }}
                onPointerLeave={() => {
                  pointerDown.current = false;
                  setHovered((cur) => (cur === step.id ? undefined : cur));
                }}
                onFocus={(e) => {
                  const fromPointer = pointerDown.current;
                  pointerDown.current = false;
                  if (fromPointer || keyNav.current) return;
                  if (e.currentTarget.matches(":focus-visible") && step.id !== selectedId) {
                    onSelect(step.id, false);
                  }
                }}
                onClick={() => {
                  pointerDown.current = false;
                  onSelect(step.id, true);
                }}
                onKeyDown={(e) => handleKeyDown(e, index)}
              >
                <span className={s.label}>
                  <span className={s.name}>
                    {depth > 0 && <CornerDownRight className={s.branch} size={12} aria-hidden />}
                    <span title={step.label}>{step.label}</span>
                  </span>
                  <span className={s.meta}>
                    <Mark step={step} />
                    {step.statusLabel}
                    {step.duration !== null && <span>{shortDuration(step.duration)}</span>}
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
      {timed && (
        <div className={s.axis} aria-hidden>
          <span>0</span>
          <span>{shortDuration(scale / 2)}</span>
          <span>{shortDuration(scale)}</span>
        </div>
      )}
    </div>
  );
}
