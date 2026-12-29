/**
 * #102 对话内时间顺序活动流渲染组件：
 * - 单条命令、阶段说明正文、折叠工具组、授权裁片反馈、审批卡片、运行中追加与最终回答按事件真实顺序穿插
 * - 浅色清透纸面感、暗色足够对比；1px 细线图标与低调状态尾勾；禁止大灰框与连续嵌套卡片
 * - 用户手动展开某一组后，保持展开不因后续事件帧自动合上；支持键盘 Arrow / Enter / Space / Esc
 */
import {
  useEffect,
  useId,
  useRef,
  useState,
  type KeyboardEvent as ReactKeyboardEvent,
  type ReactNode,
} from "react";
import {
  AlertCircle,
  Check,
  ChevronRight,
  Copy,
  CornerUpLeft,
  LoaderCircle,
  RotateCcw,
  ScanEye,
  ShieldQuestion,
  Terminal,
  Wrench,
  X,
} from "lucide-react";
import { api, type NormalizedBox, type ResearchRun, type RunDetail } from "@/api";
import { AgentApprovalCard, type AgentApprovalItem } from "./AgentApprovalCard";
import {
  buildHistoricalToolRecords,
  formatCommandDisplay,
  groupActivitySegments,
  summarizeHistoricalTools,
  type ActivityEntry,
  type ActivitySegment,
  type HistoricalToolRecord,
} from "./activityStream";
import type { SteeringEntry } from "./runControl";
import { formatLocationBadges, type PublicToolCall } from "./timelineModel";
import s from "./InlineActivityStream.module.css";

const shortDuration = (ms: number) =>
  ms < 1000
    ? `${Math.round(ms)}ms`
    : ms < 60_000
      ? `${(ms / 1000).toFixed(1)}s`
      : `${Math.floor(ms / 60_000)}m ${Math.floor((ms % 60_000) / 1000)}s`;

async function copyPlainText(text: string): Promise<boolean> {
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text);
      return true;
    }
    const area = document.createElement("textarea");
    area.value = text;
    area.setAttribute("readonly", "");
    area.style.position = "fixed";
    area.style.opacity = "0";
    document.body.append(area);
    area.select();
    const ok = document.execCommand("copy");
    area.remove();
    return ok;
  } catch {
    return false;
  }
}

function CallTailIcon({ call, reduced }: { call: PublicToolCall; reduced: boolean }) {
  if (call.status === "running" || call.status === "approved_pending") {
    return (
      <LoaderCircle
        size={12}
        strokeWidth={1.6}
        className={reduced ? s.tailRunning : `${s.tailRunning} ${s.spin}`}
        aria-label="运行中"
      />
    );
  }
  if (call.status === "approval") {
    return (
      <ShieldQuestion size={12} strokeWidth={1.6} className={s.tailWarning} aria-label="待确认" />
    );
  }
  if (call.status === "success" && call.resultOk === true) {
    return <Check size={12} strokeWidth={1.6} className={s.tailOk} aria-label="已完成" />;
  }
  if (call.status === "error") {
    return <AlertCircle size={12} strokeWidth={1.6} className={s.tailError} aria-label="失败" />;
  }
  return <X size={12} strokeWidth={1.6} className={s.tailMuted} aria-label="未执行" />;
}

function ToolDetailLine({ call, reduced }: { call: PublicToolCall; reduced: boolean }) {
  const display = formatCommandDisplay(call);
  const badges = formatLocationBadges(call.locations, call.evidenceIds, 4);
  const isError = call.status === "error";
  return (
    <li className={s.detailRow} data-status={call.status}>
      <div className={s.detailTop}>
        <Terminal size={12} strokeWidth={1.5} className={s.rowIcon} aria-hidden="true" />
        <code className={s.cmdCode}>{display.command}</code>
        {display.pageLabel ? <span className={s.pageTag}>{display.pageLabel}</span> : null}
        <span className={s.cmdBrief}>{display.brief}</span>
        {call.durationMs !== undefined ? (
          <span className={s.duration}>{shortDuration(call.durationMs)}</span>
        ) : null}
        <span className={s.tailIcon}>
          <CallTailIcon call={call} reduced={reduced} />
        </span>
      </div>
      {call.summary ? (
        <p className={s.detailSummary} data-error={isError || undefined}>
          {call.summary}
        </p>
      ) : null}
      {badges.length > 0 ? (
        <div className={s.locRow}>
          {badges.map((badge) => (
            <span key={badge} className={s.locTag}>
              {badge}
            </span>
          ))}
        </div>
      ) : null}
    </li>
  );
}

function SingleToolSegment({
  segment,
  expanded,
  reduced,
  onToggle,
  onKeyDown,
}: {
  segment: Extract<ActivitySegment, { kind: "tool_single" }>;
  expanded: boolean;
  reduced: boolean;
  onToggle: () => void;
  onKeyDown: (event: ReactKeyboardEvent<HTMLButtonElement>) => void;
}) {
  const detailsId = useId();
  const { call } = segment;
  const display = formatCommandDisplay(call);
  const badges = formatLocationBadges(call.locations, call.evidenceIds, 4);
  const hasDetails = Boolean(call.summary || badges.length > 0 || display.pageLabel);
  const isError = call.status === "error";

  return (
    <div className={s.segment} data-kind="tool_single" data-status={call.status}>
      <button
        type="button"
        className={s.cmdToggle}
        data-activity-trigger="true"
        data-error={isError || undefined}
        aria-expanded={hasDetails ? expanded : undefined}
        aria-controls={hasDetails ? detailsId : undefined}
        onClick={hasDetails ? onToggle : undefined}
        onKeyDown={onKeyDown}
      >
        <Terminal size={13} strokeWidth={1.5} className={s.rowIcon} aria-hidden="true" />
        <span className={s.cmdMain}>
          <code className={s.cmdCode}>{display.command}</code>
          {display.pageCompact ? <span className={s.pageTag}>{display.pageCompact}</span> : null}
          <span className={s.cmdBrief}>{display.brief}</span>
          {isError ? <span className={s.errorTag}>失败</span> : null}
          {call.status === "denied" ? <span className={s.mutedTag}>未执行</span> : null}
          {call.status === "stopped" ? <span className={s.mutedTag}>已停止</span> : null}
          {call.status === "approval" ? <span className={s.warnTag}>待确认</span> : null}
        </span>
        {call.durationMs !== undefined ? (
          <span className={s.duration}>{shortDuration(call.durationMs)}</span>
        ) : null}
        <span className={s.tailIcon}>
          <CallTailIcon call={call} reduced={reduced} />
        </span>
      </button>
      {hasDetails && expanded ? (
        <div id={detailsId} className={s.singleDetail}>
          {display.pageLabel ? <span className={s.singleMeta}>{display.pageLabel}</span> : null}
          {call.summary ? (
            <p className={s.detailSummary} data-error={isError || undefined}>
              {call.summary}
            </p>
          ) : null}
          {badges.length > 0 ? (
            <div className={s.locRow}>
              {badges.map((badge) => (
                <span key={badge} className={s.locTag}>
                  {badge}
                </span>
              ))}
            </div>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}

function ToolGroupSegment({
  segment,
  expanded,
  reduced,
  onToggle,
  onKeyDown,
}: {
  segment: Extract<ActivitySegment, { kind: "tool_group" }>;
  expanded: boolean;
  reduced: boolean;
  onToggle: () => void;
  onKeyDown: (event: ReactKeyboardEvent<HTMLButtonElement>) => void;
}) {
  const listId = useId();
  const { summary, calls } = segment;
  const hasFailures = summary.failedCount > 0;
  const secondaryTail = [
    summary.deniedCount > 0 ? `${summary.deniedCount} 个未执行` : null,
    summary.stoppedCount > 0 ? `${summary.stoppedCount} 个已停止` : null,
  ]
    .filter(Boolean)
    .join(" · ");

  return (
    <div className={s.segment} data-kind="tool_group" data-has-error={hasFailures || undefined}>
      <button
        type="button"
        className={s.groupToggle}
        data-activity-trigger="true"
        aria-expanded={expanded}
        aria-controls={listId}
        onClick={onToggle}
        onKeyDown={onKeyDown}
      >
        <Wrench size={13} strokeWidth={1.5} className={s.rowIcon} aria-hidden="true" />
        <span className={s.groupText}>
          {summary.successText ? <span>{summary.successText}</span> : null}
          {hasFailures ? (
            <>
              {summary.successText ? <span className={s.dotSep}> · </span> : null}
              <span className={s.groupFailure}>{summary.failedCount} 个失败</span>
            </>
          ) : null}
          {secondaryTail ? (
            <>
              {summary.successText || hasFailures ? <span className={s.dotSep}> · </span> : null}
              <span className={s.groupMuted}>{secondaryTail}</span>
            </>
          ) : null}
          {!summary.successText && !hasFailures && !secondaryTail ? (
            <span>{summary.fullText}</span>
          ) : null}
        </span>
        <ChevronRight
          size={12}
          strokeWidth={1.6}
          className={s.chevron}
          data-open={expanded || undefined}
          aria-hidden="true"
        />
      </button>
      {expanded ? (
        <ul id={listId} className={s.detailList} aria-label="本组命令明细">
          {calls.map((call) => (
            <ToolDetailLine key={call.id} call={call} reduced={reduced} />
          ))}
        </ul>
      ) : null}
    </div>
  );
}

function RunningToolsSegment({
  segment,
  reduced,
}: {
  segment: Extract<ActivitySegment, { kind: "tool_running" }>;
  reduced: boolean;
}) {
  const { calls } = segment;
  const count = calls.length;
  return (
    <div className={s.runningRow} role="status" aria-live="polite">
      <LoaderCircle
        size={13}
        strokeWidth={1.6}
        className={reduced ? s.runningIcon : `${s.runningIcon} ${s.spin}`}
        aria-hidden="true"
      />
      <span className={s.runningLead}>{count > 1 ? `正在运行 ${count} 条命令` : "正在运行"}</span>
      <span className={s.runningCmds}>
        {calls.map((call, idx) => {
          const display = formatCommandDisplay(call);
          return (
            <span key={call.id} className={s.runningCmdItem}>
              {idx > 0 ? <span className={s.dotSep}>、</span> : null}
              <code className={s.cmdCode}>{display.command}</code>
              {display.pageCompact ? (
                <span className={s.pageTag}>{display.pageCompact}</span>
              ) : null}
            </span>
          );
        })}
        <span className={s.ellipsis} aria-hidden="true">
          …
        </span>
      </span>
    </div>
  );
}

function CropSegment({ page, previewUrl }: { page?: number; previewUrl?: string }) {
  return (
    <div className={s.cropRow} role="status">
      {previewUrl ? (
        <img
          src={previewUrl}
          alt={page ? `第 ${page} 页已授权选区缩略图` : "已授权选区缩略图"}
          className={s.cropThumb}
        />
      ) : (
        <span className={s.cropIconWrap} aria-hidden="true">
          <ScanEye size={13} strokeWidth={1.5} />
        </span>
      )}
      <span className={s.cropCaption}>
        <span className={s.cropStatus}>已查看本次选区</span>
        {page ? <span className={s.cropMeta}>第 {page} 页</span> : null}
      </span>
    </div>
  );
}

function steeringStatusMeta(entry: SteeringEntry): {
  label: string;
  title?: string;
  tone: "muted" | "accent" | "success" | "warning" | "danger";
} {
  switch (entry.status) {
    case "sending":
      return { label: "发送中…", tone: "muted" };
    case "received":
      return {
        label: "已接收 · 待下一步",
        title: "服务端已收到追加指令，等待下一步模型请求纳入",
        tone: "accent",
      };
    case "applied":
      return {
        label: entry.step != null ? `已纳入第 ${entry.step} 步` : "已纳入请求",
        title:
          entry.step != null
            ? `已纳入第 ${entry.step} 步模型请求，不代表模型必然照做`
            : "已纳入后续模型请求，不代表模型必然照做",
        tone: "success",
      };
    case "unapplied":
      return {
        label: "结束未采用",
        title: "本轮结束前未能纳入模型请求",
        tone: "warning",
      };
    case "failed":
      return { label: "未送达", tone: "danger" };
  }
}

function InlineSteeringItem({
  entry,
  readOnly,
  onRetry,
  onRefill,
  onCopied,
}: {
  entry: SteeringEntry;
  readOnly?: boolean;
  onRetry?: (entry: SteeringEntry) => void;
  onRefill?: (text: string) => void;
  onCopied?: (ok: boolean) => void;
}) {
  const [copyState, setCopyState] = useState<"idle" | "copied">("idle");
  const copyTimerRef = useRef(0);
  useEffect(() => () => window.clearTimeout(copyTimerRef.current), []);
  const meta = steeringStatusMeta(entry);
  const showActions = entry.status === "unapplied" || entry.status === "failed";

  async function handleCopy() {
    const ok = await copyPlainText(entry.content);
    onCopied?.(ok);
    if (ok) {
      setCopyState("copied");
      window.clearTimeout(copyTimerRef.current);
      copyTimerRef.current = window.setTimeout(() => setCopyState("idle"), 1400);
    }
  }

  return (
    <div className={s.steeringRow} data-status={entry.status} data-readonly={readOnly || undefined}>
      <div className={s.steeringHead}>
        <span className={s.steeringLead}>追加</span>
        <span className={s.steeringState} data-tone={meta.tone} title={meta.title} role="status">
          {meta.label}
        </span>
        {entry.sequence !== undefined ? (
          <span className={s.steeringSeq}>#{entry.sequence}</span>
        ) : null}
        {showActions ? (
          <span className={s.steeringActions}>
            {!readOnly && entry.status === "failed" && entry.retryable && onRetry ? (
              <button type="button" className={s.steeringBtn} onClick={() => onRetry(entry)}>
                <RotateCcw size={11} strokeWidth={1.7} aria-hidden="true" />
                <span>重试</span>
              </button>
            ) : null}
            {onRefill ? (
              <button
                type="button"
                className={s.steeringBtn}
                title="回填到输入框"
                onClick={() => onRefill(entry.content)}
              >
                <CornerUpLeft size={11} strokeWidth={1.7} aria-hidden="true" />
                <span>回填</span>
              </button>
            ) : null}
            <button
              type="button"
              className={s.steeringBtn}
              aria-label="复制追加内容"
              title="复制追加内容"
              onClick={() => void handleCopy()}
            >
              {copyState === "copied" ? (
                <Check size={11} strokeWidth={1.8} aria-hidden="true" />
              ) : (
                <Copy size={11} strokeWidth={1.7} aria-hidden="true" />
              )}
            </button>
          </span>
        ) : null}
      </div>
      <p className={s.steeringText}>{entry.content}</p>
      {entry.status === "failed" && entry.error ? (
        <p className={s.steeringError} role="alert">
          {entry.error}
        </p>
      ) : null}
    </div>
  );
}

/* ------------------------------------------- main inline stream view */

export interface InlineActivityStreamProps {
  entries: readonly ActivityEntry[];
  calls: readonly PublicToolCall[];
  approvals: readonly AgentApprovalItem[];
  steeringEntries: readonly SteeringEntry[];
  cropPreviewUrl?: string;
  hasAnswerText: boolean;
  live: boolean;
  waitingApproval: boolean;
  reconnecting: boolean;
  reduced: boolean;
  renderAnswer: () => ReactNode;
  onApprove: (approvalId: string, acceptedSteps?: number[]) => Promise<void>;
  onDeny: (approvalId: string) => Promise<void>;
  onLocatePreview?: (target: {
    fileId: string;
    kind: "notes" | "draft";
    page: number | null;
    box?: NormalizedBox | null;
  }) => void;
  onReloadStudioLayer?: (fileId: string, kind: "notes" | "draft") => void;
  resolveFileName?: (fileId: string) => string | undefined;
  onRetrySteering: (entry: SteeringEntry) => void;
  onRefillDraft: (text: string) => void;
  onCopied: (ok: boolean) => void;
}

export function InlineActivityStream({
  entries,
  calls,
  approvals,
  steeringEntries,
  cropPreviewUrl,
  hasAnswerText,
  live,
  waitingApproval,
  reconnecting,
  reduced,
  renderAnswer,
  onApprove,
  onDeny,
  onLocatePreview,
  onReloadStudioLayer,
  resolveFileName,
  onRetrySteering,
  onRefillDraft,
  onCopied,
}: InlineActivityStreamProps) {
  const [expandedKeys, setExpandedKeys] = useState<ReadonlySet<string>>(() => new Set());

  const approvalById = new Map(approvals.map((item) => [item.approvalId, item]));
  const approvalCallIds = new Set(approvals.map((item) => item.callId));
  const steeringByKey = new Map(steeringEntries.map((item) => [item.key, item]));

  const segments = groupActivitySegments({
    entries,
    calls,
    approvalCallIds,
    hasAnswerText,
  });

  // 兜底：若有未登记进 entries 的审批或追加（例如旧流程或对账补齐），按顺序追加在尾端
  const renderedApprovals = new Set(
    segments.filter((seg) => seg.kind === "approval").map((seg) => seg.approvalId),
  );
  const extraApprovals = approvals.filter((item) => !renderedApprovals.has(item.approvalId));

  const renderedSteerings = new Set(
    segments.filter((seg) => seg.kind === "steering").map((seg) => seg.entryKey),
  );
  const extraSteerings = steeringEntries.filter((item) => !renderedSteerings.has(item.key));

  const hasRunningSegment = segments.some((seg) => seg.kind === "tool_running");
  const showBottomSpinner =
    live && !hasRunningSegment && !waitingApproval && !reconnecting && !hasAnswerText;

  function toggleKey(key: string) {
    setExpandedKeys((prev) => {
      const next = new Set(prev);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });
  }

  function handleTriggerKeyDown(
    event: ReactKeyboardEvent<HTMLButtonElement>,
    key: string,
    isOpen: boolean,
  ) {
    if (event.key === "Escape" && isOpen) {
      event.preventDefault();
      event.stopPropagation();
      toggleKey(key);
      return;
    }
    if (event.key !== "ArrowDown" && event.key !== "ArrowUp") return;
    const container = event.currentTarget.closest('[data-activity-stream="true"]');
    if (!container) return;
    const buttons = Array.from(
      container.querySelectorAll<HTMLButtonElement>('[data-activity-trigger="true"]'),
    );
    const index = buttons.indexOf(event.currentTarget);
    if (index === -1 || buttons.length < 2) return;
    event.preventDefault();
    const nextIndex =
      event.key === "ArrowDown"
        ? (index + 1) % buttons.length
        : (index - 1 + buttons.length) % buttons.length;
    buttons[nextIndex]?.focus();
  }

  if (
    segments.length === 0 &&
    extraApprovals.length === 0 &&
    extraSteerings.length === 0 &&
    !showBottomSpinner
  ) {
    return null;
  }

  return (
    <div className={s.stream} data-activity-stream="true">
      {segments.map((segment) => {
        if (segment.kind === "tool_single") {
          const isOpen = expandedKeys.has(segment.key);
          return (
            <SingleToolSegment
              key={segment.key}
              segment={segment}
              expanded={isOpen}
              reduced={reduced}
              onToggle={() => toggleKey(segment.key)}
              onKeyDown={(event) => handleTriggerKeyDown(event, segment.key, isOpen)}
            />
          );
        }
        if (segment.kind === "tool_group") {
          const isOpen = expandedKeys.has(segment.key);
          return (
            <ToolGroupSegment
              key={segment.key}
              segment={segment}
              expanded={isOpen}
              reduced={reduced}
              onToggle={() => toggleKey(segment.key)}
              onKeyDown={(event) => handleTriggerKeyDown(event, segment.key, isOpen)}
            />
          );
        }
        if (segment.kind === "tool_running") {
          return <RunningToolsSegment key={segment.key} segment={segment} reduced={reduced} />;
        }
        if (segment.kind === "progress") {
          return (
            <p key={segment.key} className={s.progressParagraph}>
              {segment.message}
            </p>
          );
        }
        if (segment.kind === "crop") {
          return <CropSegment key={segment.key} page={segment.page} previewUrl={cropPreviewUrl} />;
        }
        if (segment.kind === "approval") {
          const approval = approvalById.get(segment.approvalId);
          if (!approval) return null;
          return (
            <div key={segment.key} className={s.approvalSlot}>
              <AgentApprovalCard
                approval={approval}
                fileName={
                  approval.preview ? resolveFileName?.(approval.preview.file_id) : undefined
                }
                onApprove={onApprove}
                onDeny={onDeny}
                onLocatePreview={onLocatePreview}
                onReloadStudioLayer={onReloadStudioLayer}
              />
            </div>
          );
        }
        if (segment.kind === "steering") {
          const entry = steeringByKey.get(segment.entryKey);
          if (!entry) return null;
          return (
            <InlineSteeringItem
              key={segment.key}
              entry={entry}
              onRetry={onRetrySteering}
              onRefill={onRefillDraft}
              onCopied={onCopied}
            />
          );
        }
        if (segment.kind === "failure") {
          return (
            <div key={segment.key} className={s.failureRow} role="alert">
              <AlertCircle size={13} strokeWidth={1.6} aria-hidden="true" />
              <span>{segment.message}</span>
            </div>
          );
        }
        if (segment.kind === "answer") {
          return (
            <div key={segment.key} className={s.answerSlot}>
              {renderAnswer()}
            </div>
          );
        }
        return null;
      })}

      {extraSteerings.map((entry) => (
        <InlineSteeringItem
          key={entry.key}
          entry={entry}
          onRetry={onRetrySteering}
          onRefill={onRefillDraft}
          onCopied={onCopied}
        />
      ))}

      {extraApprovals.map((approval) => (
        <div key={approval.approvalId} className={s.approvalSlot}>
          <AgentApprovalCard
            approval={approval}
            fileName={approval.preview ? resolveFileName?.(approval.preview.file_id) : undefined}
            onApprove={onApprove}
            onDeny={onDeny}
            onLocatePreview={onLocatePreview}
            onReloadStudioLayer={onReloadStudioLayer}
          />
        </div>
      ))}

      {showBottomSpinner ? (
        <div className={s.bottomSpinner} aria-hidden="true">
          <LoaderCircle size={13} strokeWidth={1.6} className={reduced ? undefined : s.spin} />
        </div>
      ) : null}
    </div>
  );
}

/* --------------------------------------- historical read-only blocks */

/**
 * 持久历史只读“本轮追加”紧凑区：
 * - 仅展示服务端 GET /steer 真实取回并匹配到本 session + run 的条目
 * - 不冒充实时事件顺序，不支持重试，保留复制与回填能力
 */
export function HistoricalSteeringSection({
  entries,
  label = "本轮追加",
  onRefill,
  onCopied,
}: {
  entries: readonly SteeringEntry[];
  label?: string;
  onRefill?: (text: string) => void;
  onCopied?: (ok: boolean) => void;
}) {
  if (entries.length === 0) return null;
  return (
    <section className={s.historySteering} aria-label={label}>
      <div className={s.historySteeringHead}>
        <span>{label}</span>
        <span className={s.historySteeringCount}>{entries.length}</span>
      </div>
      <div className={s.historySteeringList}>
        {entries.map((entry) => (
          <InlineSteeringItem
            key={entry.key}
            entry={entry}
            readOnly
            onRefill={onRefill}
            onCopied={onCopied}
          />
        ))}
      </div>
    </section>
  );
}

/**
 * 历史只读可证实操作记录：
 * - 刷新后无实时活动流，按需从 runDetail 读取已证实的 tool 节点，绝不编造 progress / 裁片 / 审批
 */
export function HistoricalToolsStrip({ run, detail }: { run: ResearchRun; detail?: RunDetail }) {
  const listId = useId();
  const [expanded, setExpanded] = useState(false);
  const [loaded, setLoaded] = useState<{ key: string; detail: RunDetail } | null>(null);
  const [loading, setLoading] = useState(false);
  const [failed, setFailed] = useState(false);
  const abortRef = useRef<AbortController | null>(null);

  const key = `${run.session_id}:${run.run_id}`;
  useEffect(
    () => () => {
      abortRef.current?.abort();
      abortRef.current = null;
    },
    [key],
  );
  const effectiveDetail = detail ?? (loaded?.key === key ? loaded.detail : undefined);
  const records: HistoricalToolRecord[] = buildHistoricalToolRecords(effectiveDetail);
  const summary = summarizeHistoricalTools(records);

  if (run.mode !== "agent") return null;

  function handleToggle() {
    const next = !expanded;
    setExpanded(next);
    if (next && !effectiveDetail && !loading) {
      abortRef.current?.abort();
      const controller = new AbortController();
      abortRef.current = controller;
      setLoading(true);
      setFailed(false);
      void api
        .runDetail(run.session_id, run.run_id, controller.signal)
        .then((row) => {
          if (!controller.signal.aborted) {
            setLoaded({ key, detail: row });
          }
        })
        .catch(() => {
          if (!controller.signal.aborted) {
            setFailed(true);
          }
        })
        .finally(() => {
          if (abortRef.current === controller) {
            abortRef.current = null;
          }
          if (!controller.signal.aborted) {
            setLoading(false);
          }
        });
    }
  }

  return (
    <div className={s.segment} data-kind="history_tools">
      <button
        type="button"
        className={s.groupToggle}
        aria-expanded={expanded}
        aria-controls={listId}
        onClick={handleToggle}
      >
        <Wrench size={13} strokeWidth={1.5} className={s.rowIcon} aria-hidden="true" />
        <span className={s.groupText}>
          {records.length > 0 ? (
            <span className={summary.failedCount > 0 ? s.groupFailure : undefined}>
              {summary.text}
            </span>
          ) : effectiveDetail ? (
            <span>本轮无已记录工具操作</span>
          ) : (
            <span>查看已记录操作</span>
          )}
        </span>
        <ChevronRight
          size={12}
          strokeWidth={1.6}
          className={s.chevron}
          data-open={expanded || undefined}
          aria-hidden="true"
        />
      </button>
      {expanded ? (
        <div id={listId} className={s.detailList}>
          {loading ? (
            <p className={s.historyHint} role="status">
              正在读取已记录操作…
            </p>
          ) : failed ? (
            <p className={s.historyHint} role="alert">
              读取操作记录失败，请打开时间线重试。
            </p>
          ) : records.length === 0 ? (
            <p className={s.historyHint}>历史快照未包含细分工具调用记录。</p>
          ) : (
            records.map((rec) => {
              const isErr =
                rec.status === "failed" ||
                rec.status === "interrupted" ||
                rec.status === "disconnected";
              return (
                <div key={rec.id} className={s.detailRow}>
                  <div className={s.detailTop}>
                    <Terminal
                      size={12}
                      strokeWidth={1.5}
                      className={s.rowIcon}
                      aria-hidden="true"
                    />
                    <code className={s.cmdCode}>{rec.command}</code>
                    <span className={s.cmdBrief}>{rec.brief}</span>
                    {rec.durationMs !== null ? (
                      <span className={s.duration}>{shortDuration(rec.durationMs)}</span>
                    ) : null}
                    <span className={s.tailIcon}>
                      {rec.status === "completed" ? (
                        <Check
                          size={12}
                          strokeWidth={1.6}
                          className={s.tailOk}
                          aria-label="已完成"
                        />
                      ) : isErr ? (
                        <AlertCircle
                          size={12}
                          strokeWidth={1.6}
                          className={s.tailError}
                          aria-label="失败"
                        />
                      ) : (
                        <X
                          size={12}
                          strokeWidth={1.6}
                          className={s.tailMuted}
                          aria-label="未完成"
                        />
                      )}
                    </span>
                  </div>
                </div>
              );
            })
          )}
        </div>
      ) : null}
    </div>
  );
}
