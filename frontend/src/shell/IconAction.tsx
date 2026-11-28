/** 标题栏里的 28px 图标按钮：悬停或键盘聚焦时出说明，样式走全局 .iconAction */
import type { ReactNode } from "react";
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
  return (
    <Tooltip content={label}>
      <button
        type="button"
        className="iconAction"
        aria-label={label}
        onClick={onClick}
        disabled={disabled}
      >
        {children}
      </button>
    </Tooltip>
  );
}
