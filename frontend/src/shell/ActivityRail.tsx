/** 侧栏左缘的图标列：在文件与会话之间切换，最下面是模型接入；选中项是一块抬起的表面 */
import type { ReactNode } from "react";
import { FolderOpen, MessageSquare, Settings } from "lucide-react";
import { motion } from "motion/react";
import { Tooltip } from "@/components/arc/tooltip/tooltip";
import type { Shelf } from "./model";

const ITEMS: { value: Shelf; label: string; icon: ReactNode }[] = [
  { value: "files", label: "文件", icon: <FolderOpen size={18} strokeWidth={1.7} /> },
  { value: "sessions", label: "会话", icon: <MessageSquare size={18} strokeWidth={1.7} /> },
];

/** 图标列本体，只负责切换，状态在上层 */
export function ShelfRail({
  shelf,
  onChange,
  settingsOpen,
  onOpenSettings,
}: {
  shelf: Shelf;
  onChange: (shelf: Shelf) => void;
  settingsOpen: boolean;
  onOpenSettings: () => void;
}) {
  return (
    <nav className="shelfRail" aria-label="侧栏内容">
      {ITEMS.map((item) => (
        <Tooltip key={item.value} content={item.label} side="right">
          <button
            type="button"
            className="shelfRailItem"
            aria-label={item.label}
            aria-pressed={!settingsOpen && shelf === item.value}
            onClick={() => onChange(item.value)}
          >
            {/* 设置页打开时高亮让给齿轮，同一时刻只有一块抬起的面 */}
            {!settingsOpen && shelf === item.value && (
              <motion.span
                layoutId="shelf-rail-active"
                className="shelfRailActive"
                transition={{ type: "spring", bounce: 0, duration: 0.32 }}
              />
            )}
            <span className="shelfRailIcon">{item.icon}</span>
          </button>
        </Tooltip>
      ))}

      <div className="shelfRailBottom">
        <Tooltip content="模型接入" side="right">
          <button
            type="button"
            className="shelfRailItem"
            aria-label="模型接入"
            aria-pressed={settingsOpen}
            onClick={onOpenSettings}
          >
            {settingsOpen && (
              <motion.span
                layoutId="shelf-rail-active"
                className="shelfRailActive"
                transition={{ type: "spring", bounce: 0, duration: 0.32 }}
              />
            )}
            <span className="shelfRailIcon">
              <Settings size={18} strokeWidth={1.7} />
            </span>
          </button>
        </Tooltip>
      </div>
    </nav>
  );
}
