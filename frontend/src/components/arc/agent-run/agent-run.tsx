// Arc Kit Agent Run 的折叠交互，许可见上级目录 LICENSE。
import {
  useId,
  useRef,
  useState,
  type KeyboardEvent as ReactKeyboardEvent,
  type ReactNode,
} from "react";
import { ChevronDown, ListChecks } from "lucide-react";
import { motion, useReducedMotion } from "motion/react";
import styles from "./agent-run.module.css";

export interface AgentRunFoldProps {
  active: boolean;
  summary: string;
  children: ReactNode;
}

export function AgentRunFold({ active, summary, children }: AgentRunFoldProps) {
  const [open, setOpen] = useState(false);
  const listId = useId();
  const buttonRef = useRef<HTMLButtonElement>(null);
  const reduce = useReducedMotion();
  const visible = !active || open;

  const markEngaged = () => {
    if (!active && !open) setOpen(true);
  };

  const handleKeyDown = (event: ReactKeyboardEvent<HTMLDivElement>) => {
    if (event.key !== "Escape" || event.defaultPrevented || !active || !open) return;
    event.preventDefault();
    event.stopPropagation();
    setOpen(false);
    buttonRef.current?.focus();
  };

  return (
    <div className={styles.root} onKeyDown={handleKeyDown}>
      {active ? (
        <button
          ref={buttonRef}
          type="button"
          className={styles.fold}
          aria-expanded={open}
          aria-controls={listId}
          onClick={() => setOpen((current) => !current)}
        >
          <ListChecks className={styles.icon} size={14} strokeWidth={1.75} aria-hidden="true" />
          <span className={styles.summary}>{summary}</span>
          <ChevronDown className={styles.chevron} size={14} strokeWidth={1.75} aria-hidden="true" />
        </button>
      ) : null}
      <motion.div
        id={listId}
        className={styles.listWrap}
        data-collapsed={!visible || undefined}
        initial={false}
        inert={!visible}
        animate={
          visible
            ? { height: "auto", opacity: 1, transitionEnd: { overflow: "visible" } }
            : { height: 0, opacity: 0, overflow: "hidden" }
        }
        transition={{
          height: reduce
            ? { duration: 0 }
            : { duration: visible ? 0.18 : 0.14, ease: [0.22, 1, 0.36, 1] },
          opacity: { duration: reduce ? 0 : visible ? 0.16 : 0.1 },
          overflow: { duration: 0 },
        }}
        onPointerDownCapture={markEngaged}
        onFocusCapture={markEngaged}
      >
        <div className={styles.list} data-active={active || undefined}>
          {children}
        </div>
      </motion.div>
    </div>
  );
}
