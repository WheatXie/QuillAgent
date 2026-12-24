import {
  useEffect,
  useId,
  useRef,
  useState,
  type KeyboardEvent as ReactKeyboardEvent,
} from "react";
import {
  AnimatePresence,
  animate,
  motion,
  useMotionValue,
  useReducedMotion,
  useTransform,
} from "motion/react";
import { FileText, FolderOpen } from "lucide-react";
import type { ChatMode, ChatScope } from "@/api";
import { useTactilePress } from "./useTactilePress";
import styles from "./ChatContextBar.module.css";

export interface ChatActivityState {
  busy: boolean;
  waitingApproval: boolean;
  activeTools: number;
}

export interface ChatContextBarProps {
  scope: ChatScope;
  onScopeChange: (scope: ChatScope) => void;
  mode: ChatMode;
  onModeChange: (mode: ChatMode) => void;
  paperName: string | null;
  fileCount: number;
  activity: ChatActivityState;
  /** 当轮实际执行模式（来自当轮真实 snapshot/meta），防止本轮 RAG 运行时切到下轮 Agent 误报工具已在跑 */
  activeTurnMode?: ChatMode | null;
  /** 本轮进行中时，如果用户修改了范围或模式，提示「下轮生效」 */
  snapshotDiffers?: boolean;
}

const EASE_STANDARD = [0.22, 1, 0.36, 1] as const;
const PRESS_SPRING = { type: "spring", stiffness: 600, damping: 32, mass: 0.72 } as const;
const RELEASE_SPRING = { type: "spring", stiffness: 460, damping: 28, mass: 0.75 } as const;
const SCOPE_PRESS_OPTIONS = {
  minHoldMs: 75,
  pressSpring: PRESS_SPRING,
  releaseSpring: RELEASE_SPRING,
} as const;

function clamp(value: number, min: number, max: number): number {
  return value < min ? min : value > max ? max : value;
}

/**
 * 成组互斥的范围切换（单篇 / 全项目）：
 * - 外端贴合容器圆角（9px），相邻内角在未选中时收紧（3.5px），选中项独自舒展到 9px
 * - 各自拥有轮廓与按压弹性，无廉价滑块色块跨格；按住移出取消不改真实选中值
 */
function ScopeSegment({
  side,
  label,
  selected,
  reduced,
  tabIndex,
  buttonRef,
  onSelect,
  onKeyDown,
}: {
  side: "left" | "right";
  label: string;
  selected: boolean;
  reduced: boolean;
  tabIndex: number;
  buttonRef: (node: HTMLButtonElement | null) => void;
  onSelect: () => void;
  onKeyDown: (event: ReactKeyboardEvent<HTMLButtonElement>) => void;
}) {
  const {
    pressed,
    progress: pressP,
    begin,
    end,
  } = useTactilePress({
    reduced,
    ...SCOPE_PRESS_OPTIONS,
  });
  const selectP = useMotionValue(selected ? 1 : 0);

  useEffect(() => {
    const target = selected ? 1 : 0;
    if (reduced) {
      selectP.jump(target);
      return;
    }
    const controls = animate(selectP, target, {
      duration: 0.24,
      ease: EASE_STANDARD,
    });
    return () => controls.stop();
  }, [selected, reduced, selectP]);

  const innerRadius = useTransform(() => {
    const s = clamp(selectP.get(), 0, 1);
    const p = clamp(pressP.get(), 0, 1);
    return 3.5 + s * 5.5 + p * 1.1;
  });

  const scale = useTransform(() => 1 - pressP.get() * 0.04);

  const cornerStyle =
    side === "left"
      ? {
          borderTopLeftRadius: 9,
          borderBottomLeftRadius: 9,
          borderTopRightRadius: innerRadius,
          borderBottomRightRadius: innerRadius,
        }
      : {
          borderTopRightRadius: 9,
          borderBottomRightRadius: 9,
          borderTopLeftRadius: innerRadius,
          borderBottomLeftRadius: innerRadius,
        };

  return (
    <motion.button
      ref={buttonRef}
      type="button"
      role="radio"
      aria-checked={selected}
      tabIndex={tabIndex}
      className={styles.scopeBtn}
      data-selected={selected || undefined}
      data-pressed={pressed || undefined}
      style={{ ...cornerStyle, scale }}
      onPointerDown={(event) => {
        if (event.button === 0) begin();
      }}
      onPointerUp={() => end(false)}
      onPointerLeave={() => end(true)}
      onPointerCancel={() => end(true)}
      onBlur={() => end(true)}
      onKeyDown={(event) => {
        if (event.key === " " || event.key === "Enter") begin();
        onKeyDown(event);
      }}
      onKeyUp={() => end(false)}
      onClick={() => {
        if (!selected) onSelect();
      }}
    >
      <span className={styles.scopeLabel}>{label}</span>
    </motion.button>
  );
}

/**
 * QuillAgent 专属「研究取景框」图标（24 单位网格、1.75 线宽、居中不动）：
 * - 关闭（快速检索）：开放四角线框 + 空心中心点，轻盈静止
 * - 开启（研究 Agent）：四角收束锁定、核心向内充实并留出负形中心、四向刻度伸展，带一次轻盈落位弹动
 * - 执行中：外圈弧线匀速运行；等待审批：角落出现克制的琥珀色提示点
 */
function ResearchApertureGlyph({
  active,
  running,
  waitingApproval,
  reduced,
}: {
  active: boolean;
  running: boolean;
  waitingApproval: boolean;
  reduced: boolean;
}) {
  const uid = useId();
  const activeP = useMotionValue(active ? 1 : 0);
  const popScale = useMotionValue(1);
  const prevActive = useRef(active);

  useEffect(() => {
    const wasActive = prevActive.current;
    prevActive.current = active;

    if (reduced) {
      activeP.jump(active ? 1 : 0);
      popScale.jump(1);
      return;
    }

    const fillCtrl = animate(activeP, active ? 1 : 0, {
      duration: 0.32,
      ease: EASE_STANDARD,
    });

    let popCtrl: ReturnType<typeof animate> | null = null;
    if (active && !wasActive) {
      popCtrl = animate(popScale, [1, 1.09, 1], {
        duration: 0.34,
        times: [0, 0.4, 1],
        ease: EASE_STANDARD,
      });
    } else if (!active) {
      popCtrl = animate(popScale, 1, { duration: 0.16, ease: "easeOut" });
    }

    return () => {
      fillCtrl.stop();
      popCtrl?.stop();
    };
  }, [active, reduced, activeP, popScale]);

  // 中心核：从空心圆环（stroke 1.75）向内填充成实心并保留负形圆心
  const coreFillWidth = useTransform(() => activeP.get() * 5.2);
  const coreFillOpacity = useTransform(() => clamp(activeP.get() * 3.5, 0, 1));
  const holeRadius = useTransform(() => clamp((activeP.get() - 0.35) / 0.65, 0, 1) * 1.15);
  const frameStroke = useTransform(() => 1.65 + activeP.get() * 0.25);

  // 四向精读刻度：随开启平滑伸出
  const tickOpacity = useTransform(() => clamp((activeP.get() - 0.15) / 0.75, 0, 1));
  const tickTopY1 = useTransform(() => 6.4 - activeP.get() * 1.9);
  const tickBottomY2 = useTransform(() => 17.6 + activeP.get() * 1.9);
  const tickLeftX1 = useTransform(() => 6.4 - activeP.get() * 1.9);
  const tickRightX2 = useTransform(() => 17.6 + activeP.get() * 1.9);

  return (
    <motion.svg
      className={styles.agentGlyph}
      viewBox="0 0 24 24"
      fill="none"
      aria-hidden="true"
      style={{ scale: popScale }}
    >
      <defs>
        <clipPath id={`${uid}-core`}>
          <circle cx="12" cy="12" r="3.6" />
        </clipPath>
      </defs>

      {/* 外四角定位框：始终保持正向与清晰边界 */}
      <motion.path
        d="M4.25 8.25V6.25C4.25 5.15 5.15 4.25 6.25 4.25H8.25"
        stroke="currentColor"
        strokeLinecap="round"
        strokeLinejoin="round"
        style={{ strokeWidth: frameStroke }}
      />
      <motion.path
        d="M15.75 4.25H17.75C18.85 4.25 19.75 5.15 19.75 6.25V8.25"
        stroke="currentColor"
        strokeLinecap="round"
        strokeLinejoin="round"
        style={{ strokeWidth: frameStroke }}
      />
      <motion.path
        d="M19.75 15.75V17.75C19.75 18.85 18.85 19.75 17.75 19.75H15.75"
        stroke="currentColor"
        strokeLinecap="round"
        strokeLinejoin="round"
        style={{ strokeWidth: frameStroke }}
      />
      <motion.path
        d="M8.25 19.75H6.25C5.15 19.75 4.25 18.85 4.25 17.75V15.75"
        stroke="currentColor"
        strokeLinecap="round"
        strokeLinejoin="round"
        style={{ strokeWidth: frameStroke }}
      />

      {/* 四向精读刻度：开启研究 Agent 时锁定 */}
      <motion.g
        stroke="currentColor"
        strokeWidth="1.65"
        strokeLinecap="round"
        style={{ opacity: tickOpacity }}
      >
        <motion.line x1="12" y1={tickTopY1} x2="12" y2="7.1" />
        <motion.line x1="12" y1="16.9" x2="12" y2={tickBottomY2} />
        <motion.line x1={tickLeftX1} y1="12" x2="7.1" y2="12" />
        <motion.line x1="16.9" y1="12" x2={tickRightX2} y2="12" />
      </motion.g>

      {/* 核心圆环：开启时从边缘向内填充，再留出负形圆心 */}
      <g clipPath={`url(#${uid}-core)`}>
        <motion.circle
          cx="12"
          cy="12"
          r="3.6"
          fill="none"
          stroke="currentColor"
          style={{ strokeWidth: coreFillWidth, opacity: coreFillOpacity }}
        />
      </g>
      <circle cx="12" cy="12" r="3.1" fill="none" stroke="currentColor" strokeWidth="1.7" />
      <motion.circle cx="12" cy="12" r={holeRadius} className={styles.agentGlyphCutout} />

      {/* 执行中轨道弧：不盖住中心符号，静默传达正在自主执行 */}
      {running && !waitingApproval ? (
        <g className={reduced ? undefined : styles.glyphOrbit}>
          <path
            d="M12 2.25A9.75 9.75 0 0 1 20.6 7.4"
            stroke="currentColor"
            strokeWidth="1.75"
            strokeLinecap="round"
            opacity="0.72"
          />
        </g>
      ) : null}
    </motion.svg>
  );
}

export function ChatContextBar({
  scope,
  onScopeChange,
  mode,
  onModeChange,
  paperName,
  fileCount,
  activity,
  activeTurnMode = null,
  snapshotDiffers = false,
}: ChatContextBarProps) {
  const reduced = useReducedMotion() ?? false;
  const agentActive = mode === "agent";
  const waitingApproval = activity.waitingApproval;
  // 仅当正在运行的回合本身是研究 Agent（或已触发工具/审批）时才进入执行态，避免 RAG 运行中切开关误报
  const agentRunning = Boolean(
    activity.busy &&
    (activeTurnMode === "agent" ||
      (activeTurnMode === null && (activity.activeTools > 0 || waitingApproval))),
  );
  const nextTurnPending = Boolean(activity.busy && snapshotDiffers);

  // 跟踪范围切换方向：单篇(0) -> 全项目(1) 为 +1，反向为 -1（不用 ref 避免 render 读 ref）
  const [scopeNav, setScopeNav] = useState<{ prev: ChatScope; dir: 1 | -1 }>({
    prev: scope,
    dir: 1,
  });
  if (scopeNav.prev !== scope) {
    setScopeNav({ prev: scope, dir: scope === "project" ? 1 : -1 });
  }
  const scopeDir = scopeNav.dir;

  const fileBtnRef = useRef<HTMLButtonElement | null>(null);
  const projectBtnRef = useRef<HTMLButtonElement | null>(null);

  const agentPress = useTactilePress({ reduced, ...SCOPE_PRESS_OPTIONS });
  const agentScale = useTransform(() => 1 - agentPress.progress.get() * 0.036);

  function handleScopeKeyDown(event: ReactKeyboardEvent<HTMLButtonElement>) {
    if (event.key === "ArrowRight" || event.key === "ArrowDown" || event.key === "End") {
      event.preventDefault();
      if (scope !== "project") onScopeChange("project");
      projectBtnRef.current?.focus();
    } else if (event.key === "ArrowLeft" || event.key === "ArrowUp" || event.key === "Home") {
      event.preventDefault();
      if (scope !== "file") onScopeChange("file");
      fileBtnRef.current?.focus();
    }
  }

  const metaTitle =
    scope === "project" ? `全项目共 ${fileCount} 篇文献` : (paperName ?? "未打开文献");

  type StatusCue = {
    text: string;
    tone: "warning" | "accent" | "muted";
  };

  const statusCues: StatusCue[] = [];
  if (waitingApproval) {
    statusCues.push({ text: "待确认", tone: "warning" });
  } else if (agentRunning) {
    statusCues.push({
      text: activity.activeTools > 0 ? `工具 ${activity.activeTools}` : "执行中",
      tone: "accent",
    });
  }
  if (nextTurnPending) {
    statusCues.push({ text: "下轮生效", tone: "accent" });
  }

  const isCriticalStatus = statusCues.length > 0;
  if (!isCriticalStatus) {
    statusCues.push({
      text: activity.busy ? "检索中" : agentActive ? "多步工具" : "单轮检索",
      tone: "muted",
    });
  }

  return (
    <div
      className={styles.bar}
      role="region"
      aria-label="检索范围与对话模式"
      data-agent={agentActive || undefined}
      data-busy={agentRunning || undefined}
      data-approval={waitingApproval || undefined}
    >
      {/* 顶部细线随研究模式与审批态整体联动，不画霓虹光晕 */}
      <motion.span
        className={styles.topRail}
        aria-hidden="true"
        initial={false}
        animate={{
          scaleX: agentActive || agentRunning || waitingApproval ? 1 : 0,
          opacity: agentActive || agentRunning || waitingApproval ? 1 : 0,
        }}
        transition={reduced ? { duration: 0 } : { duration: 0.28, ease: EASE_STANDARD }}
      />

      <div className={styles.controlRow}>
        <div className={styles.scopeGroup} role="radiogroup" aria-label="检索范围">
          <ScopeSegment
            side="left"
            label="单篇"
            selected={scope === "file"}
            reduced={reduced}
            tabIndex={scope === "file" ? 0 : -1}
            buttonRef={(node) => {
              fileBtnRef.current = node;
            }}
            onSelect={() => onScopeChange("file")}
            onKeyDown={handleScopeKeyDown}
          />
          <ScopeSegment
            side="right"
            label="全项目"
            selected={scope === "project"}
            reduced={reduced}
            tabIndex={scope === "project" ? 0 : -1}
            buttonRef={(node) => {
              projectBtnRef.current = node;
            }}
            onSelect={() => onScopeChange("project")}
            onKeyDown={handleScopeKeyDown}
          />
        </div>

        <motion.button
          type="button"
          className={styles.agentBtn}
          data-active={agentActive || undefined}
          data-running={agentRunning || undefined}
          data-approval={waitingApproval || undefined}
          data-pressed={agentPress.pressed || undefined}
          style={{ scale: agentScale }}
          aria-pressed={agentActive}
          aria-label={`研究 Agent 模式：${agentActive ? "已开启" : "已关闭"}`}
          title={
            agentActive
              ? "研究 Agent 已开启：可自主检索、精读、运行 Python 与写笔记"
              : "快速单轮检索模式：直接基于检索片段作答"
          }
          onPointerDown={(event) => {
            if (event.button === 0) agentPress.begin();
          }}
          onPointerUp={() => agentPress.end(false)}
          onPointerLeave={() => agentPress.end(true)}
          onPointerCancel={() => agentPress.end(true)}
          onBlur={() => agentPress.end(true)}
          onKeyDown={(event) => {
            if (event.key === " " || event.key === "Enter") agentPress.begin();
          }}
          onKeyUp={() => agentPress.end(false)}
          onClick={() => onModeChange(agentActive ? "rag" : "agent")}
        >
          <span className={styles.agentGlyphWrap}>
            <ResearchApertureGlyph
              active={agentActive}
              running={agentRunning}
              waitingApproval={waitingApproval}
              reduced={reduced}
            />
            {waitingApproval ? <span className={styles.approvalDot} aria-hidden="true" /> : null}
          </span>
          <span className={styles.agentLabel}>研究 Agent</span>
        </motion.button>
      </div>

      {/* 材料说明条：随单篇/全项目方向平滑交接，绝不重叠错读 */}
      <div className={styles.metaRow} title={metaTitle}>
        <div className={styles.metaViewport}>
          <AnimatePresence initial={false} mode="popLayout" custom={scopeDir}>
            <motion.div
              key={scope === "project" ? `project-${fileCount}` : `file-${paperName ?? "none"}`}
              className={styles.metaSlide}
              custom={scopeDir}
              initial={reduced ? { opacity: 0 } : { opacity: 0, x: scopeDir * 10 }}
              animate={{ opacity: 1, x: 0 }}
              exit={
                reduced
                  ? { opacity: 0 }
                  : {
                      opacity: 0,
                      x: -scopeDir * 10,
                      transition: { duration: 0.12, ease: EASE_STANDARD },
                    }
              }
              transition={reduced ? { duration: 0 } : { duration: 0.18, ease: EASE_STANDARD }}
            >
              {scope === "project" ? (
                <>
                  <FolderOpen
                    size={12}
                    strokeWidth={1.75}
                    className={styles.metaIcon}
                    aria-hidden="true"
                  />
                  <span className={styles.metaText} data-numeric="true">
                    全项目 · {fileCount} 篇
                  </span>
                </>
              ) : (
                <>
                  <FileText
                    size={12}
                    strokeWidth={1.75}
                    className={styles.metaIcon}
                    aria-hidden="true"
                  />
                  <span className={styles.metaText} data-empty={!paperName || undefined}>
                    {paperName ?? "未打开文献"}
                  </span>
                </>
              )}
            </motion.div>
          </AnimatePresence>
        </div>

        <span
          className={styles.metaStatusGroup}
          data-critical={isCriticalStatus || undefined}
          title={statusCues.map((cue) => cue.text).join(" · ")}
        >
          {statusCues.map((cue, index) => (
            <span key={cue.text} className={styles.metaStatusItem}>
              {index > 0 ? (
                <span className={styles.metaStatusSep} aria-hidden="true">
                  ·
                </span>
              ) : null}
              <span className={styles.metaStatus} data-tone={cue.tone}>
                {cue.text}
              </span>
            </span>
          ))}
        </span>
      </div>
    </div>
  );
}
