/** 侧栏左缘唯一导航轨：常驻左栏公共壳内，切栏不丢键盘焦点；双端弹性指示条 + 定制向内填充图标 */
import { useLayoutEffect, useRef, useState, type KeyboardEvent } from "react";
import {
  animate,
  motion,
  useMotionValue,
  useReducedMotion,
  useTransform,
  type AnimationPlaybackControls,
} from "motion/react";
import { Tooltip } from "@/components/arc/tooltip/tooltip";
import type { Shelf } from "./model";
import { sessionsPanel, settingsPanel } from "./panelModules";
import { FilesGlyph, SessionsGlyph, SettingsGlyph } from "./NavGlyphs";

const ITEMS: { value: Shelf; label: string }[] = [
  { value: "files", label: "文件" },
  { value: "sessions", label: "会话" },
];

// 与 index.css .shelfRailGroup 中的按钮高度(36px) + 间距(4px) 严格对齐
const ROW_STEP = 40;
const IND_HEIGHT = 16;
const IND_OFFSET = 10; // (36 - 16) / 2
const TAB_EASE = [0.22, 1, 0.36, 1] as const;

function indexOfShelf(shelf: Shelf | null) {
  return Math.max(
    0,
    ITEMS.findIndex((item) => item.value === shelf),
  );
}

function barBoundsOf(shelf: Shelf | null) {
  const index = indexOfShelf(shelf);
  const top = index * ROW_STEP + IND_OFFSET;
  return { top, bottom: top + IND_HEIGHT };
}

/** 唯一侧栏导航轨：状态由 App 持有，点击切栏不卸载自身 */
export function ShelfRail({
  shelf,
  onChange,
  settingsOpen,
  onOpenSettings,
}: {
  shelf: Shelf | null;
  onChange: (shelf: Shelf | null) => void;
  settingsOpen: boolean;
  onOpenSettings: () => void;
}) {
  const reduced = useReducedMotion() ?? false;
  const buttonRefs = useRef<(HTMLButtonElement | null)[]>([]);
  const [pressedId, setPressedId] = useState<string | null>(null);

  const initialBounds = barBoundsOf(shelf);
  const barTop = useMotionValue(initialBounds.top);
  const barBottom = useMotionValue(initialBounds.bottom);
  const barHeight = useTransform(() => Math.max(6, barBottom.get() - barTop.get()));

  const topAnim = useRef<AnimationPlaybackControls | null>(null);
  const bottomAnim = useRef<AnimationPlaybackControls | null>(null);
  const isFirst = useRef(true);

  useLayoutEffect(() => {
    const target = barBoundsOf(shelf);

    if (isFirst.current) {
      isFirst.current = false;
      barTop.jump(target.top);
      barBottom.jump(target.bottom);
      return;
    }

    topAnim.current?.stop();
    bottomAnim.current?.stop();

    if (reduced) {
      barTop.jump(target.top);
      barBottom.jump(target.bottom);
      return;
    }

    // 中途反向切栏时，从眼前两个端点的真实位置无缝接续
    const currTop = barTop.get();
    const currBottom = barBottom.get();
    const currCenter = (currTop + currBottom) * 0.5;
    const nextCenter = (target.top + target.bottom) * 0.5;

    if (Math.abs(nextCenter - currCenter) < 0.5) {
      topAnim.current = animate(barTop, target.top, {
        duration: 0.16,
        ease: [0.22, 1, 0.36, 1],
      });
      bottomAnim.current = animate(barBottom, target.bottom, {
        duration: 0.16,
        ease: [0.22, 1, 0.36, 1],
      });
      return;
    }

    // 前沿先伸向目的地，后沿约 95ms 后追上
    const movingDown = nextCenter > currCenter;
    const leadOpts = { duration: 0.19, delay: 0, ease: [0.22, 1, 0.36, 1] as const };
    const trailOpts = { duration: 0.21, delay: 0.095, ease: [0.22, 1, 0.36, 1] as const };

    if (movingDown) {
      bottomAnim.current = animate(barBottom, target.bottom, leadOpts);
      topAnim.current = animate(barTop, target.top, trailOpts);
    } else {
      topAnim.current = animate(barTop, target.top, leadOpts);
      bottomAnim.current = animate(barBottom, target.bottom, trailOpts);
    }

    return () => {
      topAnim.current?.stop();
      bottomAnim.current?.stop();
    };
  }, [shelf, reduced, barTop, barBottom]);

  const handleNavKeyDown = (event: KeyboardEvent<HTMLButtonElement>, index: number) => {
    let nextIdx: number | null = null;
    if (event.key === "ArrowDown") {
      nextIdx = (index + 1) % ITEMS.length;
    } else if (event.key === "ArrowUp") {
      nextIdx = (index - 1 + ITEMS.length) % ITEMS.length;
    } else if (event.key === "Home") {
      nextIdx = 0;
    } else if (event.key === "End") {
      nextIdx = ITEMS.length - 1;
    }
    if (nextIdx !== null) {
      event.preventDefault();
      buttonRefs.current[nextIdx]?.focus();
    }
  };

  const activeIndex = indexOfShelf(shelf);

  return (
    <nav className="shelfRail" aria-label="侧栏内容">
      <div className="shelfRailGroup">
        {/* 连续书签衔接层：与右侧亮白内页同面同描边，切换文件/会话时带上下凹弧平滑滑动 */}
        <motion.div
          className="shelfRailActiveTab"
          aria-hidden="true"
          initial={false}
          animate={{ y: activeIndex * ROW_STEP }}
          transition={reduced ? { duration: 0 } : { duration: 0.24, ease: TAB_EASE }}
        >
          <motion.svg
            className="shelfRailFillet shelfRailFilletTop"
            width="10"
            height="10"
            viewBox="0 0 10 10"
            fill="none"
            aria-hidden="true"
            initial={false}
            animate={{ opacity: activeIndex > 0 ? 1 : 0 }}
            transition={reduced ? { duration: 0 } : { duration: 0.16, ease: TAB_EASE }}
          >
            <path
              d="M10 0 L10 10 L0 10 L0 9.5 A9.5 9.5 0 0 0 9.5 0 Z"
              fill="var(--shelf-folio-bg)"
            />
            <path
              d="M9.5 0 A9.5 9.5 0 0 1 0 9.5"
              stroke="var(--shelf-folio-border)"
              strokeWidth="1"
            />
          </motion.svg>
          <svg
            className="shelfRailFillet shelfRailFilletBottom"
            width="10"
            height="10"
            viewBox="0 0 10 10"
            fill="none"
            aria-hidden="true"
          >
            <path
              d="M10 10 L10 0 L0 0 L0 0.5 A9.5 9.5 0 0 1 9.5 10 Z"
              fill="var(--shelf-folio-bg)"
            />
            <path
              d="M0 0.5 A9.5 9.5 0 0 1 9.5 10"
              stroke="var(--shelf-folio-border)"
              strokeWidth="1"
            />
          </svg>
        </motion.div>

        {/* 左侧细长选中指示条：落在书签左缘内侧，设置弹窗打开时温和退让 */}
        <motion.span
          className="shelfRailIndicator"
          data-dim={settingsOpen || undefined}
          aria-hidden="true"
          style={{ y: barTop, height: barHeight }}
        />

        {ITEMS.map((item, index) => {
          const isCurrentShelf = shelf === item.value;
          const isActive = !settingsOpen && isCurrentShelf;
          const isPressed = pressedId === item.value;

          return (
            <Tooltip
              key={item.value}
              content={`${isCurrentShelf ? "收起" : "展开"}${item.label}栏`}
              side="right"
            >
              <button
                ref={(node) => {
                  buttonRefs.current[index] = node;
                }}
                type="button"
                className="shelfRailItem"
                aria-label={item.label}
                aria-pressed={isActive}
                aria-controls={`shelf-${item.value}`}
                aria-expanded={isCurrentShelf}
                data-current={isCurrentShelf || undefined}
                data-pressed={isPressed || undefined}
                onPointerDown={(event) => {
                  if (event.button !== 0) return;
                  setPressedId(item.value);
                }}
                onPointerLeave={() => {
                  setPressedId((curr) => (curr === item.value ? null : curr));
                }}
                onPointerCancel={() => {
                  setPressedId((curr) => (curr === item.value ? null : curr));
                }}
                onPointerUp={() => {
                  setPressedId((curr) => (curr === item.value ? null : curr));
                }}
                onPointerEnter={item.value === "sessions" ? sessionsPanel.prepare : undefined}
                onFocus={item.value === "sessions" ? sessionsPanel.prepare : undefined}
                onKeyDown={(event) => handleNavKeyDown(event, index)}
                onClick={() => onChange(isCurrentShelf ? null : item.value)}
              >
                <span className="shelfRailSurface" aria-hidden="true" />
                <motion.span
                  className="shelfRailIcon"
                  animate={{ scale: isPressed && !reduced ? 0.9 : 1 }}
                  transition={
                    reduced ? { duration: 0 } : { type: "spring", stiffness: 540, damping: 36 }
                  }
                >
                  {item.value === "files" ? (
                    <FilesGlyph active={isCurrentShelf} />
                  ) : (
                    <SessionsGlyph active={isCurrentShelf} />
                  )}
                </motion.span>
              </button>
            </Tooltip>
          );
        })}
      </div>

      <div className="shelfRailBottom">
        <span className="shelfRailDivider" aria-hidden="true" />
        <Tooltip content="设置" side="right">
          <button
            type="button"
            className="shelfRailItem shelfRailSettings"
            aria-label="设置"
            aria-pressed={settingsOpen}
            data-pressed={pressedId === "settings" || undefined}
            onPointerDown={(event) => {
              if (event.button !== 0) return;
              setPressedId("settings");
            }}
            onPointerLeave={() => {
              setPressedId((curr) => (curr === "settings" ? null : curr));
            }}
            onPointerCancel={() => {
              setPressedId((curr) => (curr === "settings" ? null : curr));
            }}
            onPointerUp={() => {
              setPressedId((curr) => (curr === "settings" ? null : curr));
            }}
            onPointerEnter={settingsPanel.prepare}
            onFocus={settingsPanel.prepare}
            onClick={onOpenSettings}
          >
            {settingsOpen && <span className="shelfRailSettingsTick" aria-hidden="true" />}
            <span className="shelfRailSurface" aria-hidden="true" />
            <motion.span
              className="shelfRailIcon"
              animate={{ scale: pressedId === "settings" && !reduced ? 0.9 : 1 }}
              transition={
                reduced ? { duration: 0 } : { type: "spring", stiffness: 540, damping: 36 }
              }
            >
              <SettingsGlyph active={settingsOpen} />
            </motion.span>
          </button>
        </Tooltip>
      </div>
    </nav>
  );
}
