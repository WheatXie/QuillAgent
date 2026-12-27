import type { ReactNode } from "react";
import { motion, useReducedMotion } from "motion/react";
import { ChevronDown, BookOpen, PenTool, FilePenLine, Check } from "lucide-react";
import * as Popover from "@radix-ui/react-popover";
import { Tooltip } from "@/components/arc/tooltip/tooltip";
import SegmentedControl from "@/components/arc/segmented-control/segmented-control";
import { inks, inkColor, type Ink } from "./ink";
import type { Mode } from "./protocol";
import s from "./Tools.module.css";

const options = [
  { value: "read", label: "阅读" },
  { value: "notes", label: "批注" },
  { value: "draft", label: "编辑" },
];
const glyph = { read: BookOpen, notes: PenTool, draft: FilePenLine };

export function Modes({ mode, change }: { mode: Mode; change: (mode: Mode) => void }) {
  const Icon = glyph[mode];
  return (
    <div className={s.modes}>
      <SegmentedControl
        label="文献模式"
        className={s.segments}
        options={options}
        value={mode}
        onValueChange={(v) => change(v as Mode)}
      />
      <label className={s.compact}>
        <Icon size={16} />
        <span>{options.find((o) => o.value === mode)?.label}</span>
        <ChevronDown size={12} />
        <select aria-label="文献模式" value={mode} onChange={(e) => change(e.target.value as Mode)}>
          {options.map((o) => (
            <option value={o.value} key={o.value}>
              {o.label}
            </option>
          ))}
        </select>
      </label>
    </div>
  );
}

type ActionProps = {
  label: string;
  children: ReactNode;
  current?: boolean;
  disabled?: boolean;
  onClick: () => void;
  className?: string;
};
export function Action({
  label,
  children,
  current,
  disabled,
  onClick,
  className = "",
}: ActionProps) {
  const reduced = useReducedMotion();
  return (
    <Tooltip content={label} side="bottom">
      <motion.button
        type="button"
        className={s.action + " " + className}
        aria-label={label}
        aria-pressed={current}
        disabled={disabled}
        onClick={onClick}
        whileTap={reduced || disabled ? undefined : { scale: 0.91 }}
        transition={{ type: "spring", stiffness: 500, damping: 23 }}
      >
        {children}
      </motion.button>
    </Tooltip>
  );
}
export function Popup({
  label,
  trigger,
  children,
  disabled = false,
  onOpenChange,
  align = "start",
  open,
}: {
  label: string;
  trigger: ReactNode;
  children: ReactNode;
  disabled?: boolean;
  onOpenChange?: (value: boolean) => void;
  align?: "start" | "center" | "end";
  open?: boolean;
}) {
  return (
    <Popover.Root open={open} onOpenChange={onOpenChange}>
      <Popover.Trigger
        type="button"
        disabled={disabled}
        className={s.action}
        aria-label={label}
        title={label}
      >
        {trigger}
      </Popover.Trigger>
      <Popover.Portal>
        <Popover.Content
          className={s.popup}
          aria-label={label}
          align={align}
          sideOffset={7}
          collisionPadding={10}
        >
          {children}
        </Popover.Content>
      </Popover.Portal>
    </Popover.Root>
  );
}
export function Option({
  children,
  onClick,
  disabled,
  current,
}: {
  children: ReactNode;
  onClick: () => void;
  disabled?: boolean;
  current?: boolean;
}) {
  return (
    <Popover.Close type="button" className={s.option} onClick={onClick} disabled={disabled}>
      {children}
      {current && <Check size={14} />}
    </Popover.Close>
  );
}

const names: Record<Ink, string> = {
  azure: "蓝",
  jade: "绿",
  iris: "紫",
  ochre: "橙",
  rose: "玫红",
  sea: "青",
  midnight: "深蓝",
  coral: "浅粉",
};
export function Swatches({ ink, onChange }: { ink: Ink; onChange: (next: Ink) => void }) {
  return (
    <div className={s.swatches} role="group" aria-label="标注颜色">
      {inks.map((tone) => (
        <button
          type="button"
          key={tone}
          style={{ color: inkColor(tone) }}
          title={names[tone]}
          aria-label={names[tone]}
          aria-pressed={ink === tone}
          onClick={() => onChange(tone)}
        >
          <span />
        </button>
      ))}
    </div>
  );
}
