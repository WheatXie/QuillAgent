import { useId, useState } from "react";
import { AnimatePresence, motion, useReducedMotion } from "motion/react";
import { ChevronDown, FileText, FolderOpen } from "lucide-react";
import type { ChatMode, ChatScope } from "@/api";
import type { SnapshotDiffResult } from "./chatHubLogic";
import styles from "./ChatContextBar.module.css";

export interface ChatActivityState {
  busy: boolean;
  waitingApproval: boolean;
  activeTools: number;
  reconnecting?: boolean;
  cancelling?: boolean;
  needsVerify?: boolean;
}

export interface ChatContextBarProps {
  scope: ChatScope;
  mode: ChatMode;
  paperName: string | null;
  fileCount: number;
  activity: ChatActivityState;
  /** 本轮冻结快照与下轮配置的对比结果（只读展示，绝不改写本轮状态） */
  snapshotDiff: SnapshotDiffResult;
  /** 下轮是否已开启协作核对（只做轻状态提示，不重复铺设顶部按钮） */
  team?: boolean;
  /** 会话记忆是否启用 */
  memoryEnabled?: boolean;
}

const EASE_STANDARD = [0.22, 1, 0.36, 1] as const;

function scopeLabel(scope: ChatScope, fileCount: number): string {
  return scope === "project" ? `全项目 · ${fileCount} 篇` : "当前论文";
}

function modeLabel(mode: ChatMode): string {
  return mode === "rag" ? "快速问答" : "研究";
}

export function ChatContextBar({
  scope,
  mode,
  paperName,
  fileCount,
  activity,
  snapshotDiff,
  team = false,
  memoryEnabled = true,
}: ChatContextBarProps) {
  const reduced = useReducedMotion() ?? false;
  const detailsId = useId();
  const [expanded, setExpanded] = useState(false);

  const waitingApproval = activity.waitingApproval;
  const hasLockedTurn = activity.busy && snapshotDiff.lockedScope !== null;
  const executingScope: ChatScope = hasLockedTurn ? (snapshotDiff.lockedScope as ChatScope) : scope;
  const executingMode: ChatMode =
    activity.busy && snapshotDiff.lockedMode ? snapshotDiff.lockedMode : mode;
  const executingFileName = hasLockedTurn ? snapshotDiff.lockedActiveFileName : paperName;

  const agentRunning = Boolean(
    activity.busy &&
    (executingMode === "agent" ||
      (snapshotDiff.lockedMode === null && (activity.activeTools > 0 || waitingApproval))),
  );
  const nextTurnPending = Boolean(activity.busy && snapshotDiff.differs);

  type StatusCue = {
    text: string;
    tone: "warning" | "danger" | "accent" | "muted";
  };

  const statusCues: StatusCue[] = [];
  if (activity.cancelling) {
    statusCues.push({ text: "停止中", tone: "warning" });
  } else if (activity.reconnecting) {
    statusCues.push({ text: "重连中", tone: "warning" });
  } else if (activity.needsVerify) {
    statusCues.push({ text: "待核对", tone: "danger" });
  } else if (waitingApproval) {
    statusCues.push({ text: "待确认", tone: "warning" });
  } else if (agentRunning) {
    statusCues.push({
      text: activity.activeTools > 0 ? `工具 ${activity.activeTools}` : "执行中",
      tone: "accent",
    });
  } else if (activity.busy) {
    statusCues.push({ text: "检索中", tone: "muted" });
  }

  if (nextTurnPending) {
    statusCues.push({ text: "下轮生效", tone: "accent" });
  }

  if (!activity.busy && !activity.needsVerify) {
    if (mode === "rag") {
      statusCues.push({ text: "快速问答", tone: "muted" });
    }
    if (team && mode === "agent") {
      statusCues.push({ text: "协作核对", tone: "accent" });
    }
  }

  const isCriticalStatus = Boolean(
    activity.cancelling ||
    activity.reconnecting ||
    activity.needsVerify ||
    waitingApproval ||
    agentRunning ||
    nextTurnPending,
  );
  const displayScope = scopeLabel(executingScope, fileCount);
  const displayFile = executingFileName ?? (executingScope === "file" ? "未打开文献" : null);

  const summaryTitleParts = [
    activity.busy ? `本轮：${displayScope}` : displayScope,
    displayFile ?? undefined,
    nextTurnPending ? `下轮生效：${snapshotDiff.reasons.join("、")}` : undefined,
  ].filter(Boolean);
  const summaryTitle = summaryTitleParts.join(" · ");

  return (
    <div
      className={styles.bar}
      role="region"
      aria-label="当前问答上下文"
      data-busy={activity.busy || undefined}
      data-approval={waitingApproval || undefined}
      data-expanded={expanded || undefined}
    >
      <div className={styles.row}>
        <button
          type="button"
          className={styles.summaryBtn}
          aria-label={summaryTitle}
          aria-expanded={expanded}
          aria-controls={detailsId}
          title={`${summaryTitle}（点击展开完整上下文）`}
          onClick={() => setExpanded((open) => !open)}
        >
          {executingScope === "project" ? (
            <FolderOpen size={13} strokeWidth={1.75} className={styles.icon} aria-hidden="true" />
          ) : (
            <FileText size={13} strokeWidth={1.75} className={styles.icon} aria-hidden="true" />
          )}
          <span className={styles.scopeTag}>
            {activity.busy && <span>本轮 · </span>}
            {displayScope}
          </span>
          {displayFile ? (
            <>
              <span className={styles.sep} aria-hidden="true">
                ·
              </span>
              <span
                className={styles.fileName}
                data-empty={executingScope === "file" && !executingFileName ? "true" : undefined}
              >
                {displayFile}
              </span>
            </>
          ) : null}
          <ChevronDown
            size={12}
            strokeWidth={1.75}
            className={styles.chevron}
            data-open={expanded || undefined}
            aria-hidden="true"
          />
        </button>

        {statusCues.length > 0 ? (
          <span
            className={styles.statusGroup}
            data-critical={isCriticalStatus || undefined}
            title={
              nextTurnPending
                ? `下轮将生效：${snapshotDiff.reasons.join("、")}`
                : statusCues.map((cue) => cue.text).join(" · ")
            }
          >
            {statusCues.map((cue, index) => (
              <span key={cue.text} className={styles.statusItem}>
                {index > 0 ? (
                  <span className={styles.statusSep} aria-hidden="true">
                    ·
                  </span>
                ) : null}
                <span className={styles.status} data-tone={cue.tone}>
                  {cue.text}
                </span>
              </span>
            ))}
          </span>
        ) : null}
      </div>

      <AnimatePresence initial={false}>
        {expanded ? (
          <motion.div
            key="details"
            id={detailsId}
            className={styles.detailsClip}
            initial={reduced ? { opacity: 0 } : { height: 0, opacity: 0 }}
            animate={reduced ? { opacity: 1 } : { height: "auto", opacity: 1 }}
            exit={reduced ? { opacity: 0 } : { height: 0, opacity: 0 }}
            transition={reduced ? { duration: 0 } : { duration: 0.16, ease: EASE_STANDARD }}
          >
            <dl className={styles.details}>
              {activity.busy ? (
                <>
                  <div className={styles.detailLine}>
                    <dt>本轮执行</dt>
                    <dd>
                      {displayScope} · {modeLabel(executingMode)}
                      {executingFileName ? ` · ${executingFileName}` : ""}
                    </dd>
                  </div>
                  <div className={styles.detailLine}>
                    <dt>下轮生效</dt>
                    <dd data-changed={nextTurnPending || undefined}>
                      {scopeLabel(scope, fileCount)} · {modeLabel(mode)}
                      {paperName ? ` · ${paperName}` : " · 未打开文献"}
                    </dd>
                  </div>
                </>
              ) : (
                <>
                  <div className={styles.detailLine}>
                    <dt>检索范围</dt>
                    <dd>
                      {scopeLabel(scope, fileCount)} · {modeLabel(mode)}
                      {team && mode === "agent" ? " · 协作核对" : ""}
                      {!memoryEnabled ? " · 记忆已暂停" : ""}
                    </dd>
                  </div>
                  <div className={styles.detailLine}>
                    <dt>活动文件</dt>
                    <dd data-empty={!paperName || undefined}>{paperName ?? "未打开文献"}</dd>
                  </div>
                </>
              )}
            </dl>
          </motion.div>
        ) : null}
      </AnimatePresence>
    </div>
  );
}
