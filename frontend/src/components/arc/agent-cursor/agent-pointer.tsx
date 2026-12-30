// Arc Kit agent-cursor, d333200. See ../LICENSE.
import type { ReactNode } from "react";
import { motion, type MotionStyle, type useMotionValue } from "motion/react";
import styles from "./agent-pointer.module.css";

interface PointerProps {
  x: ReturnType<typeof useMotionValue<number>>;
  y: ReturnType<typeof useMotionValue<number>>;
  color: string;
  flip: boolean;
  ready: boolean;
  pressed?: boolean;
  reduced: boolean;
  agent?: boolean;
  children: ReactNode;
}

/** One labeled cursor: an arrow that presses and a tag that flips near the right edge. */
export function Pointer({
  x,
  y,
  color,
  flip,
  ready,
  pressed = false,
  reduced,
  agent = false,
  children,
}: PointerProps) {
  return (
    <motion.div
      className={styles.cursor}
      data-ready={ready}
      data-agent={agent}
      style={{ x, y, "--c": color } as unknown as MotionStyle}
    >
      <motion.svg
        className={styles.arrow}
        viewBox="0 0 20 20"
        animate={{ scale: pressed ? 0.84 : 1 }}
        transition={reduced ? { duration: 0 } : { duration: 0.12, ease: "easeOut" }}
      >
        <path d="M4.4 2.9 16.6 9.1c.8.4.7 1.5-.2 1.7l-5 1.2a1.1 1.1 0 0 0-.8.6l-2.2 4.7c-.4.8-1.6.7-1.8-.2L2.8 4.2c-.2-.9.8-1.7 1.6-1.3Z" />
      </motion.svg>
      <span className={styles.tag} data-flip={flip}>
        {children}
      </span>
    </motion.div>
  );
}
