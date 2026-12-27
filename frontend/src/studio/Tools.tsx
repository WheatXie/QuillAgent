import { useRef, useState, type ReactNode, type Ref } from "react";
import { motion, useReducedMotion } from "motion/react";
import { ChevronDown, BookOpen, PenTool, FilePenLine, Check, Pipette } from "lucide-react";
import * as Popover from "@radix-ui/react-popover";
import { Tooltip } from "@/components/arc/tooltip/tooltip";
import SegmentedControl from "@/components/arc/segmented-control/segmented-control";
import {
  inks,
  inkColor,
  isPresetInk,
  isRgbInk,
  type Ink,
  type PresetInk,
  type RgbInk,
} from "./ink";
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
  triggerRef,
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
  triggerRef?: Ref<HTMLButtonElement>;
  children: ReactNode;
  disabled?: boolean;
  onOpenChange?: (value: boolean) => void;
  align?: "start" | "center" | "end";
  open?: boolean;
}) {
  return (
    <Popover.Root open={open} onOpenChange={onOpenChange}>
      <Popover.Trigger
        ref={triggerRef}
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

const names: Record<PresetInk, string> = {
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
  const [draft, setDraft] = useState<string | null>(null);
  const recent = useRef<RgbInk | null>(null);
  const custom = isRgbInk(ink);
  function toggle() {
    if (draft !== null) return setDraft(null);
    if (custom) return setDraft(ink);
    if (recent.current) return setDraft(recent.current);
    const preset = isPresetInk(ink) ? ink : "azure";
    const tone = getComputedStyle(document.documentElement)
      .getPropertyValue("--paper-" + preset)
      .trim();
    setDraft(isRgbInk(tone) ? tone : "");
  }
  function apply(next: Ink) {
    if (isRgbInk(ink)) recent.current = ink;
    setDraft(null);
    if (next !== ink) onChange(next);
  }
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
          onClick={() => apply(tone)}
        >
          <span />
        </button>
      ))}
      <button
        type="button"
        className={s.custom}
        aria-label="自定颜色"
        aria-pressed={custom}
        aria-expanded={draft !== null}
        title={custom ? "自定颜色 " + ink : "自定颜色"}
        onClick={toggle}
      >
        {custom ? <span style={{ color: ink }} /> : <Pipette size={15} />}
      </button>
      {draft !== null && (
        <div className={s.rgb}>
          <label style={{ background: isRgbInk(draft) ? draft : inkColor(ink) }} title="从色板选择">
            <input
              type="color"
              aria-label="从色板选择"
              value={isRgbInk(draft) ? draft : "#000000"}
              onChange={(e) => setDraft(e.target.value)}
            />
          </label>
          <input
            type="text"
            spellCheck={false}
            autoComplete="off"
            aria-label="六位 RGB 色码"
            placeholder="#RRGGBB"
            title="输入 # 和六位十六进制色码"
            aria-invalid={!isRgbInk(draft)}
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            onKeyDown={(e) => {
              if (e.nativeEvent.isComposing) return;
              if (e.key === "Enter" && isRgbInk(draft)) {
                e.preventDefault();
                apply(draft);
              }
              if (e.key === "Escape") {
                e.stopPropagation();
                setDraft(null);
              }
            }}
          />
          <button
            type="button"
            disabled={!isRgbInk(draft)}
            onClick={() => isRgbInk(draft) && apply(draft)}
          >
            应用
          </button>
        </div>
      )}
    </div>
  );
}
