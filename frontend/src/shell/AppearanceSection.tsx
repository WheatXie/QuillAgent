/** 外观设置分区：跟随系统/浅色/深色 + 五档强调色，按住/取消/确认手感独立，即改即见 */
import { useRef, useState, type KeyboardEvent } from "react";
import { motion, useReducedMotion } from "motion/react";
import {
  resetAppearance,
  setAccentTone,
  setThemeMode,
  useAppearance,
  type AccentTone,
  type ThemeMode,
} from "./appearance";
import styles from "./appearance.module.css";

interface ThemeOption {
  value: ThemeMode;
  label: string;
}

interface AccentOption {
  value: AccentTone;
  label: string;
  swatchLight: string;
  swatchDark: string;
  checkDark: string;
}

const THEME_OPTIONS: ThemeOption[] = [
  { value: "system", label: "跟随系统" },
  { value: "light", label: "浅色" },
  { value: "dark", label: "深色" },
];

const ACCENT_OPTIONS: AccentOption[] = [
  {
    value: "neutral",
    label: "中性",
    swatchLight: "#1f1f1f",
    swatchDark: "#ececec",
    checkDark: "#141414",
  },
  {
    value: "blue",
    label: "蓝",
    swatchLight: "#0960e6",
    swatchDark: "#6ba3ff",
    checkDark: "#0c1729",
  },
  {
    value: "green",
    label: "绿",
    swatchLight: "#0a8054",
    swatchDark: "#4ad49e",
    checkDark: "#092016",
  },
  {
    value: "violet",
    label: "紫",
    swatchLight: "#683de8",
    swatchDark: "#a78bff",
    checkDark: "#170f2e",
  },
  {
    value: "orange",
    label: "橙",
    swatchLight: "#bf5104",
    swatchDark: "#f69f54",
    checkDark: "#241306",
  },
];

const OUTER_RADIUS = 11;
const INNER_RADIUS = 4;
const SELECTED_RADIUS = 10;

function segmentRadii(index: number, count: number, selected: boolean) {
  const left = index === 0 ? OUTER_RADIUS : selected ? SELECTED_RADIUS : INNER_RADIUS;
  const right = index === count - 1 ? OUTER_RADIUS : selected ? SELECTED_RADIUS : INNER_RADIUS;
  return {
    borderTopLeftRadius: left,
    borderBottomLeftRadius: left,
    borderTopRightRadius: right,
    borderBottomRightRadius: right,
  };
}

function ThemeModeGlyph({ mode, active }: { mode: ThemeMode; active: boolean }) {
  if (mode === "system") {
    return (
      <svg className={styles.modeGlyph} viewBox="0 0 20 20" aria-hidden="true">
        <circle
          cx="10"
          cy="10"
          r="6.5"
          fill="none"
          stroke="currentColor"
          strokeWidth={active ? 1.8 : 1.55}
        />
        <path d="M10 3.5A6.5 6.5 0 0 1 10 16.5Z" fill="currentColor" />
      </svg>
    );
  }
  if (mode === "light") {
    return (
      <svg className={styles.modeGlyph} viewBox="0 0 20 20" aria-hidden="true">
        <circle
          cx="10"
          cy="10"
          r="3.4"
          fill={active ? "currentColor" : "none"}
          stroke="currentColor"
          strokeWidth="1.6"
        />
        <g stroke="currentColor" strokeWidth="1.55" strokeLinecap="round">
          <line x1="10" y1="2.4" x2="10" y2="4.1" />
          <line x1="10" y1="15.9" x2="10" y2="17.6" />
          <line x1="2.4" y1="10" x2="4.1" y2="10" />
          <line x1="15.9" y1="10" x2="17.6" y2="10" />
          <line x1="4.6" y1="4.6" x2="5.8" y2="5.8" />
          <line x1="14.2" y1="14.2" x2="15.4" y2="15.4" />
          <line x1="15.4" y1="4.6" x2="14.2" y2="5.8" />
          <line x1="5.8" y1="14.2" x2="4.6" y2="15.4" />
        </g>
      </svg>
    );
  }
  return (
    <svg className={styles.modeGlyph} viewBox="0 0 20 20" aria-hidden="true">
      <path
        d="M15.4 12.1A5.8 5.8 0 0 1 7.9 4.6a6.2 6.2 0 1 0 7.5 7.5Z"
        fill={active ? "currentColor" : "none"}
        stroke="currentColor"
        strokeWidth="1.6"
        strokeLinejoin="round"
      />
    </svg>
  );
}

function SwatchCheck({ reduced }: { reduced: boolean }) {
  return (
    <svg className={styles.swatchCheck} viewBox="0 0 16 16" aria-hidden="true">
      <motion.path
        d="M3.6 8.3 6.5 11.1 12.4 5.1"
        fill="none"
        stroke="currentColor"
        strokeWidth="2.1"
        strokeLinecap="round"
        strokeLinejoin="round"
        initial={reduced ? false : { pathLength: 0, opacity: 0.4 }}
        animate={{ pathLength: 1, opacity: 1 }}
        transition={
          reduced
            ? { duration: 0 }
            : {
                pathLength: { duration: 0.2, ease: [0.22, 1, 0.36, 1] },
                opacity: { duration: 0.1 },
              }
        }
      />
    </svg>
  );
}

export function AppearanceSection() {
  const { mode, resolvedTheme, accent } = useAppearance();
  const reduced = useReducedMotion() ?? false;

  // 按住状态与选中状态分离：移出即撤回按压，不改真实选择
  const [pressedMode, setPressedMode] = useState<ThemeMode | null>(null);
  const [pressedAccent, setPressedAccent] = useState<AccentTone | null>(null);
  const modeRefs = useRef<(HTMLButtonElement | null)[]>([]);
  const accentRefs = useRef<(HTMLButtonElement | null)[]>([]);

  const isDefault = mode === "system" && accent === "neutral";

  const handleModeKeyDown = (event: KeyboardEvent<HTMLButtonElement>, index: number) => {
    const last = THEME_OPTIONS.length - 1;
    let next = -1;
    if (event.key === "ArrowRight" || event.key === "ArrowDown") {
      next = index === last ? 0 : index + 1;
    } else if (event.key === "ArrowLeft" || event.key === "ArrowUp") {
      next = index === 0 ? last : index - 1;
    } else if (event.key === "Home") {
      next = 0;
    } else if (event.key === "End") {
      next = last;
    }
    if (next < 0) return;
    event.preventDefault();
    const target = THEME_OPTIONS[next];
    if (!target) return;
    setThemeMode(target.value);
    modeRefs.current[next]?.focus();
  };

  const handleAccentKeyDown = (event: KeyboardEvent<HTMLButtonElement>, index: number) => {
    const last = ACCENT_OPTIONS.length - 1;
    let next = -1;
    if (event.key === "ArrowRight" || event.key === "ArrowDown") {
      next = index === last ? 0 : index + 1;
    } else if (event.key === "ArrowLeft" || event.key === "ArrowUp") {
      next = index === 0 ? last : index - 1;
    } else if (event.key === "Home") {
      next = 0;
    } else if (event.key === "End") {
      next = last;
    }
    if (next < 0) return;
    event.preventDefault();
    const target = ACCENT_OPTIONS[next];
    if (!target) return;
    setAccentTone(target.value);
    accentRefs.current[next]?.focus();
  };

  const shapeTransition = reduced
    ? { duration: 0 }
    : { duration: 0.24, ease: [0.22, 1, 0.36, 1] as const };
  const pressTransition = reduced
    ? { duration: 0 }
    : { type: "spring" as const, stiffness: 520, damping: 38 };

  return (
    <div className={styles.root}>
      {/* 实时纸面工作区缩略预览：直观看到桌面、侧栏、强调色与白纸阅读区关系 */}
      <div className={styles.previewCard}>
        <div className={styles.previewDesk} aria-hidden="true">
          {/* 左侧文件与导航缩略 */}
          <div className={styles.previewShelf}>
            <div className={styles.previewRail}>
              <span className={styles.previewRailTick} />
              <span className={styles.previewRailDotActive} />
              <span className={styles.previewRailDot} />
            </div>
            <div className={styles.previewTree}>
              <span className={styles.previewLineShort} />
              <div className={styles.previewRowActive}>
                <span className={styles.previewRowBar} />
                <span className={styles.previewLineStrong} />
              </div>
              <span className={styles.previewLineMuted} />
              <span className={styles.previewLineMutedShort} />
            </div>
          </div>

          {/* 中央 PDF 纸面：深浅色下均保持自然纸白 */}
          <div className={styles.previewReader}>
            <div className={styles.previewPaper}>
              <span className={styles.previewPaperTitle} />
              <span className={styles.previewPaperLine} />
              <span className={styles.previewPaperHighlight} />
              <span className={styles.previewPaperLineShort} />
            </div>
          </div>

          {/* 右侧目录与主操作缩略 */}
          <div className={styles.previewMeta}>
            <span className={styles.previewLineShort} />
            <span className={styles.previewMetaActive} />
            <span className={styles.previewLineMuted} />
            <span className={styles.previewActionBtn} />
          </div>
        </div>
        <div className={styles.previewCaption}>
          <span>
            {mode === "system"
              ? `跟随系统 · 当前为${resolvedTheme === "dark" ? "深色" : "浅色"}`
              : mode === "dark"
                ? "深色界面 · 保留论文纸面原色"
                : "浅色界面 · 淡灰桌面衬出纸面"}
          </span>
          {!isDefault && (
            <button type="button" className={styles.resetButton} onClick={resetAppearance}>
              恢复默认
            </button>
          )}
        </div>
      </div>

      {/* 明暗模式：三颗连排独立轮廓按钮 */}
      <section className={styles.section} aria-labelledby="appearance-theme-heading">
        <div className={styles.sectionHead}>
          <span id="appearance-theme-heading" className={styles.sectionLabel}>
            界面明暗
          </span>
          <span className={styles.sectionHint}>
            默认跟随系统明暗变化，切换仅影响本机，不打断当前阅读。
          </span>
        </div>

        <div
          className={styles.connectedRow}
          role="radiogroup"
          aria-labelledby="appearance-theme-heading"
        >
          {THEME_OPTIONS.map((option, index) => {
            const selected = mode === option.value;
            const pressed = pressedMode === option.value;
            const radii = segmentRadii(index, THEME_OPTIONS.length, selected);

            return (
              <motion.button
                key={option.value}
                ref={(node) => {
                  modeRefs.current[index] = node;
                }}
                type="button"
                role="radio"
                aria-checked={selected}
                tabIndex={selected ? 0 : -1}
                className={styles.modeButton}
                data-selected={selected || undefined}
                data-pressed={pressed || undefined}
                animate={{
                  ...radii,
                  scale: pressed && !reduced ? 0.972 : 1,
                }}
                transition={{
                  borderTopLeftRadius: shapeTransition,
                  borderBottomLeftRadius: shapeTransition,
                  borderTopRightRadius: shapeTransition,
                  borderBottomRightRadius: shapeTransition,
                  scale: pressTransition,
                }}
                onPointerDown={(event) => {
                  if (event.button !== 0) return;
                  setPressedMode(option.value);
                }}
                onPointerLeave={() => {
                  setPressedMode((curr) => (curr === option.value ? null : curr));
                }}
                onPointerCancel={() => {
                  setPressedMode((curr) => (curr === option.value ? null : curr));
                }}
                onPointerUp={() => {
                  setPressedMode((curr) => (curr === option.value ? null : curr));
                }}
                onClick={() => setThemeMode(option.value)}
                onKeyDown={(event) => handleModeKeyDown(event, index)}
              >
                <ThemeModeGlyph mode={option.value} active={selected} />
                <span>{option.label}</span>
              </motion.button>
            );
          })}
        </div>
      </section>

      {/* 强调色：五档精选色相，默认黑白中性 */}
      <section className={styles.section} aria-labelledby="appearance-accent-heading">
        <div className={styles.sectionHead}>
          <span id="appearance-accent-heading" className={styles.sectionLabel}>
            强调色
          </span>
          <span className={styles.sectionHint}>
            用于当前项、主操作与定位标记。默认黑白中性，随时可换回。
          </span>
        </div>

        <div
          className={styles.accentRow}
          role="radiogroup"
          aria-labelledby="appearance-accent-heading"
        >
          {ACCENT_OPTIONS.map((option, index) => {
            const selected = accent === option.value;
            const pressed = pressedAccent === option.value;
            const radii = segmentRadii(index, ACCENT_OPTIONS.length, selected);
            const swatchColor = resolvedTheme === "dark" ? option.swatchDark : option.swatchLight;
            const checkColor = resolvedTheme === "dark" ? option.checkDark : "#ffffff";

            return (
              <motion.button
                key={option.value}
                ref={(node) => {
                  accentRefs.current[index] = node;
                }}
                type="button"
                role="radio"
                aria-checked={selected}
                aria-label={
                  option.value === "neutral" ? "中性（黑白默认）" : `${option.label}色强调`
                }
                tabIndex={selected ? 0 : -1}
                className={styles.accentButton}
                data-selected={selected || undefined}
                data-pressed={pressed || undefined}
                animate={{
                  ...radii,
                  scale: pressed && !reduced ? 0.96 : 1,
                }}
                transition={{
                  borderTopLeftRadius: shapeTransition,
                  borderBottomLeftRadius: shapeTransition,
                  borderTopRightRadius: shapeTransition,
                  borderBottomRightRadius: shapeTransition,
                  scale: pressTransition,
                }}
                onPointerDown={(event) => {
                  if (event.button !== 0) return;
                  setPressedAccent(option.value);
                }}
                onPointerLeave={() => {
                  setPressedAccent((curr) => (curr === option.value ? null : curr));
                }}
                onPointerCancel={() => {
                  setPressedAccent((curr) => (curr === option.value ? null : curr));
                }}
                onPointerUp={() => {
                  setPressedAccent((curr) => (curr === option.value ? null : curr));
                }}
                onClick={() => setAccentTone(option.value)}
                onKeyDown={(event) => handleAccentKeyDown(event, index)}
              >
                <span
                  className={[
                    styles.swatchDisc,
                    option.value === "neutral" ? styles.swatchNeutral : "",
                  ]
                    .filter(Boolean)
                    .join(" ")}
                  style={
                    option.value === "neutral"
                      ? { color: checkColor }
                      : { backgroundColor: swatchColor, color: checkColor }
                  }
                >
                  {option.value === "neutral" && (
                    <svg className={styles.neutralSplit} viewBox="0 0 22 22" aria-hidden="true">
                      <circle cx="11" cy="11" r="10.5" fill="#f3f3f1" />
                      <path d="M11 0.5A10.5 10.5 0 0 0 11 21.5Z" fill="#1c1c1c" />
                    </svg>
                  )}
                  {selected && (
                    <span
                      className={
                        option.value === "neutral" ? styles.neutralCheckBadge : styles.checkWrap
                      }
                    >
                      <SwatchCheck reduced={reduced} />
                    </span>
                  )}
                </span>
                <span className={styles.accentLabel}>{option.label}</span>
              </motion.button>
            );
          })}
        </div>
      </section>

      <p className={styles.footnote}>外观改动立即生效并保存在本机浏览器，无需额外保存。</p>
    </div>
  );
}
