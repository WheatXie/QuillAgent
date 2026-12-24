/** 标题栏里的 28px 图标按钮：悬停或键盘聚焦出说明，按压移出即取消、松手轻弹 */
import { useState, type ReactNode } from "react";
import { motion, useReducedMotion } from "motion/react";
import { Tooltip } from "@/components/arc/tooltip/tooltip";

export function IconAction({
  label,
  onClick,
  disabled,
  children,
}: {
  label: string;
  onClick: () => void;
  disabled?: boolean;
  children: ReactNode;
}) {
  const reduced = useReducedMotion() ?? false;
  const [pressed, setPressed] = useState(false);

  return (
    <Tooltip content={label}>
      <motion.button
        type="button"
        className="iconAction"
        aria-label={label}
        disabled={disabled}
        data-pressed={pressed || undefined}
        animate={{ scale: pressed && !disabled && !reduced ? 0.92 : 1 }}
        transition={reduced ? { duration: 0 } : { type: "spring", stiffness: 540, damping: 36 }}
        onPointerDown={(event) => {
          if (disabled || event.button !== 0) return;
          setPressed(true);
        }}
        onPointerLeave={() => setPressed(false)}
        onPointerCancel={() => setPressed(false)}
        onPointerUp={() => setPressed(false)}
        onClick={onClick}
      >
        {children}
      </motion.button>
    </Tooltip>
  );
}
