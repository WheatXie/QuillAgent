import { useId } from "react";
import { motion, useReducedMotion } from "motion/react";
import s from "./AgentStage.module.css";

// 星点与底纹共用 11px 栅格。静止时一张纹理就能表达接管，正文附近不铺亮点。
const stars = [
  [2, 8],
  [5, 7],
  [8, 6],
  [11, 3],
  [17, 2],
  [33, 21],
  [35, 20],
  [39, 19],
  [43, 16],
  [25, 31],
  [29, 29],
];

export function AgentField() {
  const id = useId().replaceAll(":", "");
  const reduced = useReducedMotion();
  return (
    <motion.div
      aria-hidden
      className={s.field}
      initial={reduced ? false : { opacity: 0 }}
      animate={{ opacity: 1 }}
      exit={{ opacity: 0 }}
      transition={{ duration: reduced ? 0 : 0.18 }}
    >
      <svg width="100%" height="100%" focusable="false">
        <defs>
          <pattern id={id + "-dots"} width="11" height="11" patternUnits="userSpaceOnUse">
            <circle cx="5.5" cy="5.5" r="0.78" fill="currentColor" opacity="0.42" />
          </pattern>
          <pattern id={id + "-stars"} width="539" height="407" patternUnits="userSpaceOnUse">
            {stars.map(([u, v], i) => (
              <circle
                key={u}
                cx={u * 11 + 5.5}
                cy={v * 11 + 5.5}
                r={i % 3 ? 1.05 : 1.32}
                fill="currentColor"
              />
            ))}
          </pattern>
        </defs>
        <rect width="100%" height="100%" fill={"url(#" + id + "-dots)"} />
        <rect className={s.stars} width="100%" height="100%" fill={"url(#" + id + "-stars)"} />
      </svg>
    </motion.div>
  );
}
