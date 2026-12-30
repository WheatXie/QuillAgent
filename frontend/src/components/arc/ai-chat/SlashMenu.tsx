import { useEffect, useLayoutEffect, useRef, useState } from "react";
import {
  BookMarked,
  BookOpenCheck,
  Compass,
  FilePenLine,
  FileText,
  FileSearch,
  Plug,
  FolderOpen,
  ListTree,
  MessageSquarePlus,
  PenTool,
  SlidersHorizontal,
  UsersRound,
  Zap,
} from "lucide-react";
import {
  isSlashItemDisabled,
  type SlashCommandItem,
  type SlashItemIcon,
} from "@/shell/chatHubLogic";
import styles from "./SlashMenu.module.css";

const ICONS: Record<SlashItemIcon, typeof FileText> = {
  research: Compass,
  quick: Zap,
  paper: FileText,
  project: FolderOpen,
  team: UsersRound,
  memory: BookMarked,
  timeline: ListTree,
  mcp: Plug,
  papers: FileSearch,
  skill: BookOpenCheck,
  annotate: MessageSquarePlus,
  draw: PenTool,
  edit: FilePenLine,
  settings: SlidersHorizontal,
};

export interface SlashMenuProps {
  open: boolean;
  listboxId: string;
  optionIdPrefix: string;
  items: readonly SlashCommandItem[];
  activeIndex: number;
  unknownQuery: string | null;
  anchorRef: React.RefObject<HTMLElement | null>;
  onHoverIndex: (index: number) => void;
  onSelect: (item: SlashCommandItem) => void;
}

export function SlashMenu({
  open,
  listboxId,
  optionIdPrefix,
  items,
  activeIndex,
  unknownQuery,
  anchorRef,
  onHoverIndex,
  onSelect,
}: SlashMenuProps) {
  const listRef = useRef<HTMLDivElement>(null);
  const [layout, setLayout] = useState<{ placement: "above" | "below"; maxHeight: number }>({
    placement: "above",
    maxHeight: 280,
  });

  useLayoutEffect(() => {
    if (!open) return;
    function measure() {
      const anchor = anchorRef.current;
      if (!anchor) return;
      const rect = anchor.getBoundingClientRect();
      const viewportH = window.visualViewport?.height ?? window.innerHeight;
      const spaceAbove = Math.max(0, rect.top - 12);
      const spaceBelow = Math.max(0, viewportH - rect.bottom - 12);
      const placement = spaceAbove < 168 && spaceBelow > spaceAbove ? "below" : "above";
      const available = placement === "above" ? spaceAbove : spaceBelow;
      setLayout({
        placement,
        maxHeight: Math.max(120, Math.min(300, Math.floor(available - 8))),
      });
    }
    measure();
    window.addEventListener("resize", measure);
    window.addEventListener("scroll", measure, true);
    return () => {
      window.removeEventListener("resize", measure);
      window.removeEventListener("scroll", measure, true);
    };
  }, [open, anchorRef]);

  useEffect(() => {
    if (!open || items.length === 0) return;
    const activeNode = listRef.current?.querySelector<HTMLElement>(`[data-index="${activeIndex}"]`);
    activeNode?.scrollIntoView({ block: "nearest" });
  }, [open, activeIndex, items.length]);

  if (!open) return null;

  const skillCount = items.filter((item) => item.action.kind === "insert-skill").length;

  return (
    <div
      className={styles.popover}
      data-placement={layout.placement}
      style={{ maxHeight: layout.maxHeight }}
    >
      {items.length > 0 ? (
        <div
          ref={listRef}
          id={listboxId}
          role="listbox"
          aria-label="快捷命令与项目技能"
          className={styles.list}
        >
          {items.map((item, index) => {
            const Icon = ICONS[item.icon];
            const isSelected = index === activeIndex;
            return (
              <div
                key={item.id}
                id={`${optionIdPrefix}-${index}`}
                role="option"
                aria-label={[item.label, item.command, item.badge].filter(Boolean).join(" ")}
                title={item.description}
                aria-selected={isSelected}
                data-index={index}
                aria-disabled={isSlashItemDisabled(item) || undefined}
                data-group={item.group}
                data-highlighted={isSelected || undefined}
                data-active={item.active || undefined}
                data-unavailable={!item.available || undefined}
                className={styles.option}
                onMouseEnter={() => onHoverIndex(index)}
                onMouseDown={(event) => {
                  // 保持输入框焦点，避免点击选项时失焦导致选区或草稿闪动
                  event.preventDefault();
                }}
                onClick={() => onSelect(item)}
              >
                <span className={styles.iconWell} aria-hidden="true">
                  <Icon size={14} strokeWidth={1.75} />
                </span>
                <span className={styles.optionMain}>
                  <span className={styles.optionTop}>
                    <span className={styles.label}>{item.label}</span>
                    <span className={styles.command}>{item.command}</span>
                    {item.badge ? (
                      <span
                        className={styles.badge}
                        data-tone={item.active ? "accent" : !item.available ? "muted" : "neutral"}
                      >
                        {item.badge}
                      </span>
                    ) : null}
                  </span>
                  <span className={styles.desc}>{item.description}</span>
                </span>
              </div>
            );
          })}
        </div>
      ) : (
        <div id={listboxId} role="status" aria-live="polite" className={styles.unknown}>
          <span>
            未找到命令 <code>/{unknownQuery ?? ""}</code>，按 Enter 将作为普通文本发送
          </span>
        </div>
      )}

      <div className={styles.footer} aria-hidden="true">
        <span>↑↓ 选择</span>
        <span>Enter / Tab 应用</span>
        <span>Esc 关闭</span>
        {skillCount > 0 ? <span className={styles.footerSkill}>项目技能 {skillCount}</span> : null}
      </div>
    </div>
  );
}
