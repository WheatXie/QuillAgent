import {
  memo,
  useEffect,
  useId,
  useMemo,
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
import { useCopyFeedback } from "@/components/arc/lib/use-copy-feedback";
import { AgentRunFold } from "@/components/arc/agent-run/agent-run";
import { api, type ResearchRun, type RunDetail } from "@/api";
import {
  AgentApprovalCard,
  type AgentApprovalCardProps,
  type AgentApprovalItem,
} from "./AgentApprovalCard";
import {
  buildHistoricalToolRecords,
  completedActivitySummary,
  formatCommandDisplay,
  groupActivitySegments,
  summarizeToolGroup,
  type ActivityEntry,
} from "./activityStream";
import type { SteeringEntry } from "./runControl";
import { formatLocationBadges, shortDuration, type PublicToolCall } from "./timelineModel";
import type { CropPreview } from "./localCropPreview";
import s from "./InlineActivityStream.module.css";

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
        title: "已收到追加指令，等待下一步处理",
        tone: "accent",
      };
    case "applied":
      return {
        label: entry.step != null ? `已纳入第 ${entry.step} 步` : "已纳入本轮判断",
        title:
          entry.step != null
            ? `已纳入第 ${entry.step} 步的判断，不代表操作已完成`
            : "已纳入本轮判断，不代表操作已完成",
        tone: "success",
      };
    case "unapplied":
      return {
        label: entry.missing_sequence
          ? `缺少第 ${entry.missing_sequence} 条，未采用`
          : "结束未采用",
        title: "本轮已结束，未采用这条追加指令",
        tone: "warning",
      };
    case "failed":
      return { label: entry.retryable ? "收件待核对" : "未送达", tone: "danger" };
  }
}

function InlineSteeringItem({
  entry,
  onRetry,
  onRefill,
  onCopied,
}: {
  entry: SteeringEntry;
  onRetry?: (entry: SteeringEntry) => void;
  onRefill?: (text: string) => void;
  onCopied?: (ok: boolean) => void;
}) {
  const { state: copyState, copy } = useCopyFeedback(1400);
  const meta = steeringStatusMeta(entry);
  const showActions = entry.status === "unapplied" || entry.status === "failed";

  async function handleCopy() {
    const ok = await copy(entry.content);
    onCopied?.(ok);
  }

  return (
    <div className={s.steeringRow} data-status={entry.status}>
      <div className={s.steeringHead}>
        <span className={s.steeringLead}>追加</span>
        <span
          className={s.steeringState}
          data-tone={meta.tone}
          title={meta.title}
          role="status"
          aria-label={entry.status === "applied" ? meta.title : undefined}
        >
          {meta.label}
        </span>
        {entry.sequence !== undefined ? (
          <span className={s.steeringSeq}>#{entry.sequence}</span>
        ) : null}
        {showActions ? (
          <span className={s.steeringActions}>
            {entry.status === "failed" && entry.retryable && onRetry ? (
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
          {entry.retryable && !onRetry ? "本轮已结束，请核对记录后手动回填。" : entry.error}
        </p>
      ) : null}
    </div>
  );
}

function commandStatus(call: PublicToolCall) {
  switch (call.status) {
    case "approval":
      return { Icon: ShieldQuestion, label: "待确认", tone: undefined };
    case "success":
      if (call.resultOk === true) return { Icon: Check, label: "已完成" };
      return { Icon: X, label: "未确认", tone: s.mutedTag };
    case "error":
      return { Icon: AlertCircle, label: "失败", tone: s.errorTag };
    case "denied":
      return { Icon: X, label: "未执行", tone: s.mutedTag };
    case "stopped":
      return { Icon: X, label: "已停止", tone: s.mutedTag };
    case "running":
    case "approved_pending":
      return { Icon: LoaderCircle, label: "运行中" };
  }
}

function CommandName({
  display,
  compact = true,
}: {
  display: ReturnType<typeof formatCommandDisplay>;
  compact?: boolean;
}) {
  const { command, pageLabel, pageCompact } = display;
  const page = compact ? pageCompact : pageLabel;
  return (
    <>
      {command === "未知工具" ? command : <code className={s.cmdCode}>{command}</code>}
      {page && <span className={s.pageTag}>{page}</span>}
    </>
  );
}

function CommandHeading({ call, single = false }: { call: PublicToolCall; single?: boolean }) {
  const display = formatCommandDisplay(call);
  const { Icon, label, tone } = commandStatus(call);
  return (
    <>
      <Terminal
        size={single ? 13 : 12}
        strokeWidth={1.5}
        className={s.rowIcon}
        aria-hidden="true"
      />
      <span className={s.cmdMain} title={display.brief || undefined}>
        <CommandName display={display} compact={single} />
        {display.brief && <span className={s.cmdBrief}>{display.brief}</span>}
        {single && tone && <span className={tone}>{label}</span>}
      </span>
      {call.durationMs !== undefined && (
        <span className={s.duration}>{shortDuration(call.durationMs)}</span>
      )}
      <span className={s.tailIcon}>
        <Icon size={12} strokeWidth={1.6} aria-label={label} />
      </span>
    </>
  );
}

function CommandDetails({ calls, single }: { calls: PublicToolCall[]; single: boolean }) {
  return (
    <ul className={s.detailList} aria-label="本组命令明细">
      {calls.map((call) => {
        const badges = formatLocationBadges(call.locations, call.evidenceIds, 4);
        const { pageLabel } = formatCommandDisplay(call);
        return (
          <li key={call.id} className={s.detailRow} data-status={call.status}>
            {single ? (
              pageLabel && <span className={s.singleMeta}>{pageLabel}</span>
            ) : (
              <div className={s.detailTop}>
                <CommandHeading call={call} />
              </div>
            )}
            {call.summary && <p className={s.detailSummary}>{call.summary}</p>}
            {badges.length > 0 && (
              <div className={s.locRow}>
                {badges.map((badge) => (
                  <span key={badge} className={s.locTag}>
                    {badge}
                  </span>
                ))}
              </div>
            )}
          </li>
        );
      })}
    </ul>
  );
}

function GroupHeading({ calls }: { calls: PublicToolCall[] }) {
  const { successText, failureText, otherText } = summarizeToolGroup(calls);
  return (
    <span className={s.groupText}>
      {successText && <span>{successText}</span>}
      {failureText && <span className={s.groupFailure}>{failureText}</span>}
      {otherText && <span className={s.groupMuted}>{otherText}</span>}
    </span>
  );
}

function handleCommandKey(
  event: ReactKeyboardEvent<HTMLButtonElement>,
  open: boolean,
  close: () => void,
) {
  if (event.key === "Escape" && open) {
    event.preventDefault();
    event.stopPropagation();
    close();
    return;
  }
  if (event.key !== "ArrowDown" && event.key !== "ArrowUp") return;
  const stream = event.currentTarget.closest("[data-activity-stream]");
  if (!stream) return;
  const buttons = Array.from(stream.querySelectorAll<HTMLButtonElement>("[data-activity-trigger]"));
  if (buttons.length < 2) return;
  event.preventDefault();
  const next = buttons.indexOf(event.currentTarget) + (event.key === "ArrowDown" ? 1 : -1);
  buttons[(next + buttons.length) % buttons.length].focus();
}

const CommandDisclosure = memo(function CommandDisclosure({
  calls,
  historyHint,
  onExpand,
}: {
  calls: PublicToolCall[];
  historyHint?: ReactNode;
  onExpand?: () => void;
}) {
  const [open, setOpen] = useState(false);
  const id = useId();
  const single = calls.length === 1 && !historyHint;
  const first = calls[0];
  const status = single ? first.status : undefined;
  const heading = single ? (
    <CommandHeading call={first} single />
  ) : (
    <>
      <Wrench size={13} strokeWidth={1.5} className={s.rowIcon} aria-hidden="true" />
      {calls.length ? (
        <GroupHeading calls={calls} />
      ) : (
        <span className={s.groupText}>查看已记录操作</span>
      )}
      <ChevronRight size={12} strokeWidth={1.6} className={s.chevron} aria-hidden="true" />
    </>
  );
  let label;
  if (single) {
    const { command, pageLabel, brief } = formatCommandDisplay(first);
    if (
      !first.summary &&
      !pageLabel &&
      !formatLocationBadges(first.locations, first.evidenceIds, 4).length
    ) {
      return (
        <div className={s.commandRow} data-status={status}>
          {heading}
        </div>
      );
    }
    label = [command, pageLabel, brief, commandStatus(first).label].filter(Boolean).join(" ");
  }

  return (
    <div
      className={s.segment}
      data-kind={historyHint ? "history_tools" : single ? "tool_single" : "tool_group"}
    >
      <button
        type="button"
        className={s.commandRow}
        data-activity-trigger="true"
        data-status={status}
        aria-label={label}
        aria-expanded={open}
        aria-controls={open ? id : undefined}
        onClick={() => {
          if (!open) onExpand?.();
          setOpen(!open);
        }}
        onKeyDown={(event) => handleCommandKey(event, open, () => setOpen(false))}
      >
        {heading}
      </button>
      {open && (
        <div id={id}>
          {calls.length ? <CommandDetails calls={calls} single={single} /> : historyHint}
        </div>
      )}
    </div>
  );
});

function RunningTools({ calls }: { calls: PublicToolCall[] }) {
  return (
    <div className={s.runningRow} role="status">
      <LoaderCircle size={13} strokeWidth={1.6} className={s.spin} aria-hidden="true" />
      <span className={s.runningLead}>
        {calls.length > 1 ? `正在运行 ${calls.length} 条命令` : "正在运行"}
      </span>
      <span className={s.runningCmds}>
        {calls.map((call, i) => (
          <span key={call.id}>
            {i > 0 && "、"}
            <CommandName display={formatCommandDisplay(call)} />
          </span>
        ))}
        <span className={s.ellipsis} aria-hidden="true">
          …
        </span>
      </span>
    </div>
  );
}

const CropSegment = memo(function CropSegment({ preview }: { preview?: CropPreview }) {
  if (!preview)
    return (
      <div className={s.cropRow} role="status">
        <ScanEye size={13} strokeWidth={1.5} aria-hidden="true" />
        已收到图像回复
      </div>
    );
  const { image, page } = preview;
  return (
    <div className={s.cropRow} role="status">
      <canvas
        className={s.cropThumb}
        width={image.width}
        height={image.height}
        role="img"
        aria-label={`第 ${page} 页已授权选区缩略图`}
        ref={(node) => node?.getContext("2d")?.putImageData(image, 0, 0)}
      />
      <span>
        已查看本次选区
        <span className={s.cropMeta}>第 {page} 页</span>
      </span>
    </div>
  );
});

interface StreamProps extends Omit<AgentApprovalCardProps, "approval" | "fileName"> {
  entries: readonly ActivityEntry[];
  calls: PublicToolCall[];
  approvals: AgentApprovalItem[];
  steeringEntries: readonly SteeringEntry[];
  cropPreview?: CropPreview;
  waiting: boolean;
  settled?: boolean;
  children: ReactNode;
  resolveFileName?: (fileId: string) => string | undefined;
  onRetrySteering?: (entry: SteeringEntry) => void;
  onRefillDraft: (text: string) => void;
  onCopied: (ok: boolean) => void;
}

export function InlineActivityStream({
  entries,
  calls,
  approvals,
  steeringEntries,
  cropPreview,
  waiting,
  settled = false,
  children,
  resolveFileName,
  onRetrySteering,
  onRefillDraft,
  onCopied,
  ...approvalActions
}: StreamProps) {
  const hasAnswerText = !!children;
  const segments = useMemo(
    () => groupActivitySegments({ entries, calls, hasAnswerText }),
    [entries, calls, hasAnswerText],
  );
  const spinner = waiting && !children && !segments.some((s) => s.kind === "tool_running");
  if (!segments.length && !spinner) return null;

  const answerIndex = segments.findIndex((segment) => segment.kind === "answer");
  const trailingAnswer =
    answerIndex >= 0 && answerIndex === segments.length - 1 ? segments[answerIndex] : undefined;
  const bodySegments = trailingAnswer ? segments.slice(0, -1) : segments;
  const foldSummary = settled ? completedActivitySummary(segments) : undefined;

  return (
    <div className={s.stream} data-activity-stream="true">
      {bodySegments.length > 0 && (
        <AgentRunFold active={!!foldSummary} summary={foldSummary ?? ""}>
          {bodySegments.map((segment) => {
            const { key } = segment;
            switch (segment.kind) {
              case "tools":
                return <CommandDisclosure key={key} calls={segment.calls} />;
              case "tool_running":
                return <RunningTools key={key} calls={segment.calls} />;
              case "progress":
                return (
                  <p key={key} className={s.progressParagraph}>
                    {segment.message}
                  </p>
                );
              case "crop":
                return <CropSegment key={key} preview={cropPreview} />;
              case "approval": {
                const approval = approvals.find((item) => item.approvalId === segment.approvalId);
                return (
                  approval && (
                    <AgentApprovalCard
                      key={key}
                      approval={approval}
                      fileName={
                        approval.preview ? resolveFileName?.(approval.preview.file_id) : undefined
                      }
                      {...approvalActions}
                    />
                  )
                );
              }
              case "steering": {
                const entry = steeringEntries.find((item) => item.key === segment.entryKey);
                return (
                  entry && (
                    <InlineSteeringItem
                      key={key}
                      entry={entry}
                      onRetry={onRetrySteering}
                      onRefill={onRefillDraft}
                      onCopied={onCopied}
                    />
                  )
                );
              }
              case "answer":
                return <div key={key}>{children}</div>;
            }
          })}
        </AgentRunFold>
      )}
      {trailingAnswer && <div key={trailingAnswer.key}>{children}</div>}
      {spinner && (
        <div className={s.bottomSpinner} aria-hidden="true">
          <LoaderCircle size={13} strokeWidth={1.6} className={s.spin} />
        </div>
      )}
    </div>
  );
}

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
            onRefill={onRefill}
            onCopied={onCopied}
          />
        ))}
      </div>
    </section>
  );
}

export function HistoricalToolsStrip({ run, detail }: { run: ResearchRun; detail?: RunDetail }) {
  const [loaded, setLoaded] = useState<RunDetail | "loading" | "failed">();
  const request = useRef<AbortController | null>(null);
  useEffect(() => () => request.current?.abort(), []);
  if (run.mode !== "agent") return null;
  function matches(data: RunDetail) {
    return (
      data.run_id === run.run_id &&
      data.session_id === run.session_id &&
      data.assistant_id === run.assistant_id
    );
  }
  const snapshot =
    detail && matches(detail) ? detail : typeof loaded === "object" ? loaded : undefined;
  const records = buildHistoricalToolRecords(snapshot);
  async function load() {
    if (snapshot || request.current) return;
    const controller = new AbortController();
    request.current = controller;
    setLoaded("loading");
    try {
      const data = await api.runDetail(run.session_id, run.run_id, controller.signal);
      if (!matches(data)) throw new Error("记录不匹配");
      if (!controller.signal.aborted) setLoaded(data);
    } catch {
      if (!controller.signal.aborted) setLoaded("failed");
    } finally {
      request.current = null;
    }
  }
  const hint = snapshot
    ? "本轮无已记录工具操作"
    : loaded === "failed"
      ? "读取操作记录失败，重新展开可重试。"
      : "正在读取已记录操作…";
  return (
    <CommandDisclosure
      calls={records}
      historyHint={
        <span className={s.historyHint} role={loaded === "failed" ? "alert" : "status"}>
          {hint}
        </span>
      }
      onExpand={() => void load()}
    />
  );
}
