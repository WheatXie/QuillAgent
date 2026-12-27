import { useContext, useState, type ComponentProps, type ReactNode } from "react";
import * as Popover from "@radix-ui/react-popover";
import { motion, useReducedMotion } from "motion/react";
import { ArrowUpRight } from "lucide-react";
import { liveRef, type RefTarget, type RefChip } from "./refs";
import { inkColor } from "@/studio/ink";
import styles from "./InlineSources.module.css";

import { JumpToSource, AnswerSources } from "./sourceContext";
type SpanProps = ComponentProps<"span"> & { "data-evidence"?: string };
export function EvidenceSpan(props: SpanProps) {
  const mark = props["data-evidence"];
  const sources = useContext(AnswerSources);
  const scope = useContext(JumpToSource);
  if (!mark || !scope || !sources.length)
    return (
      <span className={props.className}>
        {props.children}
        {mark}
      </span>
    );
  const ids = mark.toUpperCase().match(/E\d+/g) ?? [];
  const matches = [
    ...new Set(ids.flatMap((id) => sources.filter((item) => item.evidenceIds?.includes(id)))),
  ].map((chip) => liveRef(chip, scope.files));
  const missing = ids.filter((id) => !matches.some((item) => item.evidenceIds?.includes(id)));
  const available = matches.filter((c) => !c.disabled && c.target);
  // 同一短章节经常同时返回标题和正文，默认点击优先落在该证据的正文。
  const first = available[0];
  const primary = first?.target?.paragraph
    ? (available.find(
        (c) =>
          c.target?.fileId === first.target?.fileId &&
          c.evidenceIds?.some((id) => first.evidenceIds?.includes(id)) &&
          !/^#{1,6}\s/.test(c.target?.snippet ?? ""),
      ) ?? first)
    : first;
  if (!primary?.target)
    return (
      <span>
        {props.children}
        <span className={styles.unavailable} title={matches[0]?.hint || "来源不可用或版本已变化"}>
          {mark}
        </span>
      </span>
    );
  return (
    <>
      <CitedText items={matches} main={primary.target} onJump={scope.jump}>
        {props.children}
      </CitedText>
      {missing.map((id) => (
        <span className={styles.unavailable} key={id} title="本次未确认该编号">
          [{id}]
        </span>
      ))}
    </>
  );
}

function CitedText({
  items,
  main,
  onJump,
  children,
}: {
  items: RefChip[];
  main: RefTarget;
  onJump: (target: RefTarget) => void;
  children: ReactNode;
}) {
  const [open, setOpen] = useState(false);
  const reduced = useReducedMotion();
  const ink = inkColor(main.ink ?? "azure");
  const first = items.find((c) => c.target === main);
  const position = main.paragraph ? `第 ${main.paragraph} 段` : `第 ${main.page} 页`;
  const jump = () => onJump(main);
  const hasBody = !!children && (typeof children !== "string" || !!children.trim());
  return (
    <span style={{ color: ink }} className={styles.wrapper}>
      <span
        role="link"
        tabIndex={0}
        data-inline-source={first?.evidenceIds?.join(" ")}
        className={styles.quote}
        title={first?.hint || first?.label}
        aria-description={`在原文${position}查看依据`}
        onKeyDown={(event) => {
          if (event.key === "Enter" || event.key === " ") {
            event.preventDefault();
            jump();
          }
        }}
        onClick={() => {
          if (!window.getSelection()?.toString()) jump();
        }}
      >
        {hasBody ? children : position}
      </span>
      {items.length > 1 ? (
        <Popover.Root open={open} onOpenChange={setOpen}>
          <Popover.Trigger asChild>
            <button
              type="button"
              className={styles.badge}
              aria-label={`查看这句话的 ${items.length} 处原文`}
            >
              {main.paragraph ?? main.page}
              <span>＋{items.length - 1}</span>
            </button>
          </Popover.Trigger>
          <Popover.Portal>
            <Popover.Content
              asChild
              side="bottom"
              align="start"
              sideOffset={7}
              collisionPadding={12}
            >
              <motion.div
                className={styles.sources}
                aria-label="这句话的原文"
                initial={reduced ? false : { opacity: 0, y: -4, scale: 0.98 }}
                animate={{ opacity: 1, y: 0, scale: 1 }}
                transition={{ type: "spring", stiffness: 520, damping: 36 }}
              >
                <strong>对应原文 · {items.length} 处</strong>
                {items.map((item) => (
                  <button
                    type="button"
                    key={item.id}
                    disabled={item.disabled || !item.target}
                    onClick={() => {
                      setOpen(false);
                      if (item.target) onJump(item.target);
                    }}
                  >
                    <span style={{ color: inkColor(item.target?.ink ?? "azure") }}>
                      {item.label}
                      <ArrowUpRight size={14} />
                    </span>
                    <small>{item.target?.snippet || item.hint || "来源已不可用"}</small>
                  </button>
                ))}
              </motion.div>
            </Popover.Content>
          </Popover.Portal>
        </Popover.Root>
      ) : hasBody ? (
        <button
          type="button"
          className={styles.badge}
          onClick={jump}
          aria-label={`跳转到原文${position}`}
        >
          {main.paragraph ?? main.page}
        </button>
      ) : null}
    </span>
  );
}
