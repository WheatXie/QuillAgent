import { useRef } from "react";
import { motion, type MotionValue, useMotionValueEvent } from "motion/react";
import s from "./AgentStage.module.css";

export type CursorMotion = Record<"x" | "y" | "turn" | "opacity" | "scale", MotionValue<number>>;

export function AgentCursor({
  pen,
  label,
  lane,
}: {
  pen: CursorMotion;
  label: string;
  lane: number;
}) {
  const cursor = useRef<HTMLDivElement>(null);
  const { x, y, opacity, scale, turn } = pen;
  useMotionValueEvent(x, "change", (value) => {
    const flip = String(value > innerWidth - 116);
    if (cursor.current && cursor.current.dataset.flip !== flip) cursor.current.dataset.flip = flip;
  });
  useMotionValueEvent(y, "change", (value) => {
    const above = String(value > innerHeight - 60);
    if (cursor.current && cursor.current.dataset.above !== above)
      cursor.current.dataset.above = above;
  });
  return (
    <motion.div
      ref={cursor}
      className={s.cursor}
      data-lane={lane}
      aria-hidden
      style={{ x, y, opacity }}
    >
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
      {label && <span>{label}</span>}
    </motion.div>
  );
}
