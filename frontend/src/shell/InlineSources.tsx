import { useContext, useState, type ComponentProps, type ReactNode } from "react";
import * as Popover from "@radix-ui/react-popover";
import { motion, useReducedMotion } from "motion/react";
import { ArrowUpRight } from "lucide-react";
import type { RefTarget, RefChip } from "./refs";
import { inkColor } from "@/studio/ink";
import styles from "./InlineSources.module.css";

import { JumpToSource, AnswerSources } from "./sourceContext";
type SpanProps = ComponentProps<"span"> & { "data-evidence"?: string };
export function EvidenceSpan(props: SpanProps) {
  const mark = props["data-evidence"];
  const sources = useContext(AnswerSources);
  const jump = useContext(JumpToSource);
  if (!mark || !jump || !sources.length)
    return (
      <span className={props.className}>
        {props.children}
        {mark}
      </span>
    );
  const ids = mark.toUpperCase().match(/E\d+/g) ?? [];
  const matches = [
    ...new Set(ids.flatMap((id) => sources.filter((item) => item.evidenceIds?.includes(id)))),
  ];
  const missing = ids.filter((id) => !matches.some((item) => item.evidenceIds?.includes(id)));
  const primary = matches.find((c) => !c.disabled && c.target);
  if (!primary?.target)
    return (
      <span>
        {props.children}
        <span className={styles.unavailable} title="来源不可用或版本已变化">
          {mark}
        </span>
      </span>
    );
  return (
    <>
      <CitedText items={matches} main={primary.target} onJump={jump}>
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
        aria-description={`在原文第 ${main.page} 页查看依据`}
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
        {hasBody ? children : `第 ${main.page} 页`}
      </span>
      {items.length > 1 ? (
        <Popover.Root open={open} onOpenChange={setOpen}>
          <Popover.Trigger asChild>
            <button
              type="button"
              className={styles.badge}
              aria-label={`查看这句话的 ${items.length} 处原文`}
            >
              {main.page}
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
          aria-label={`跳转到原文第 ${main.page} 页`}
        >
          {main.page}
        </button>
      ) : null}
    </span>
  );
}
