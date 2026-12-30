import type { ResearchRun, RunDetail, RunStatus, SteeringHistoryItem } from "@/api";
import type { ResumableStreamEvent, SteeringEntry } from "./runControl";
import {
  normalizeToolName,
  sanitizePublicText,
  toolDisplayName,
  type PublicToolCall,
} from "./timelineModel.ts";

// 只记录出现位置。结果、审批和追加状态分别由原有的归约器更新。
export type ActivityEntry =
  | { kind: "tool"; key: string; callId: string }
  | { kind: "progress"; key: string; message: string }
  | { kind: "crop" | "answer"; key: string }
  | { kind: "approval"; key: string; approvalId: string; callId: string }
  | { kind: "steering"; key: string; entryKey: string };

type ActivityEvent = ResumableStreamEvent | { type: "steering_entry"; entryKey: string };

function cleanId(value: unknown) {
  return typeof value === "string" ? value.trim() : "";
}

export function sanitizeProgressMessage(raw: unknown) {
  const privateText =
    /<think>|reasoning_content|[A-Za-z]:\\|(?:^|\s)[~/\\]|\/(Users|home|private|etc|tmp)\//i;
  if (typeof raw !== "string" || privateText.test(raw)) return;
  return sanitizePublicText(raw, 240);
}

const answer = { kind: "answer", key: "answer:main" } as const;

function activityAnchor(event: ActivityEvent): ActivityEntry | undefined {
  if (event.type === "tool_call" || event.type === "tool_result") {
    const callId = cleanId(event.call_id);
    if (callId) return { kind: "tool", key: `tool:${callId}`, callId };
  }
  if (event.type === "progress") {
    const id = cleanId(event.call_id);
    const message = sanitizeProgressMessage(event.message);
    if (id && message) return { kind: "progress", key: `progress:${id}`, message };
  }
  if (event.type === "approval_required" || event.type === "approval_reverified") {
    const approvalId = cleanId(event.approval_id);
    if (!approvalId) return;
    return {
      kind: "approval",
      key: `approval:${approvalId}`,
      approvalId,
      callId: cleanId(event.call_id),
    };
  }
  if (event.type === "steering_entry") {
    const entryKey = cleanId(event.entryKey);
    if (entryKey) return { kind: "steering", key: `steering:${entryKey}`, entryKey };
  }
  if (event.type === "crop_response") return { kind: "crop", key: "crop:once" };
  if (event.type === "text" && event.delta) return answer;
}

export function appendActivityEvent(
  entries: ActivityEntry[],
  event: ActivityEvent,
): ActivityEntry[] {
  const entry = activityAnchor(event);
  if (!entry || entries.some((item) => item.key === entry.key)) return entries;
  return [...entries, entry];
}

export function formatCommandDisplay({
  name,
  pageStart: start,
  pageEnd: end,
}: Pick<PublicToolCall, "name" | "pageStart" | "pageEnd">) {
  const command = normalizeToolName(name);
  let pageCompact = null;
  let pageLabel = null;
  // 页码已由 applyPublicToolEvent 校验，只对 read_file 展示。
  if (command === "read_file") {
    if (start && end) {
      pageCompact = start === end ? `p.${start}` : `p.${start}-${end}`;
      pageLabel = start === end ? `第 ${start} 页` : `第 ${start}–${end} 页`;
    } else if (start) {
      pageCompact = `p.${start}+`;
      pageLabel = `第 ${start} 页起`;
    } else if (end) {
      pageCompact = `p.1-${end}`;
      pageLabel = `至第 ${end} 页`;
    }
  }
  return {
    command: command === "unknown" ? "未知工具" : command,
    brief: command === "unknown" ? "" : toolDisplayName(command),
    pageCompact,
    pageLabel,
  };
}

const categoryLabels: Record<string, (count: number) => string> = {
  list_files: (n) => (n === 1 ? "已查看目录" : `已查看目录 ${n} 次`),
  search_project: (n) => `已检索 ${n} 次`,
  read_file: (n) => `已阅读 ${n} 段`,
  read_annotations: (n) => (n === 1 ? "已读取批注" : `已读批注 ${n} 次`),
  run_python: (n) => `已运行计算 ${n} 次`,
  write_note: (n) => `已写入 ${n} 篇笔记`,
  propose_studio: (n) => `已应用 ${n} 组改动`,
  unknown: (n) => `未知工具 ${n} 次`,
};

export function summarizeToolGroup(calls: readonly PublicToolCall[]) {
  const counts = new Map<string, number>();
  let failedCount = 0;
  let deniedCount = 0;
  let stoppedCount = 0;
  let pendingCount = 0;
  for (const call of calls) {
    if (call.status === "success" && call.resultOk === true) {
      const name = normalizeToolName(call.name);
      counts.set(name, (counts.get(name) ?? 0) + 1);
    } else if (call.status === "error") failedCount++;
    else if (call.status === "denied") deniedCount++;
    else if (call.status === "stopped") stoppedCount++;
    else pendingCount++;
  }
  const successText = Object.entries(categoryLabels)
    .map(([name, label]) => {
      const count = counts.get(name);
      return count && label(count);
    })
    .filter(Boolean)
    .join("、");
  const failureText = failedCount ? `${failedCount} 个失败` : "";
  const otherText = [
    deniedCount && `${deniedCount} 个未执行`,
    stoppedCount && `${stoppedCount} 个已停止`,
    pendingCount && `${pendingCount} 条待完成`,
  ]
    .filter(Boolean)
    .join(" · ");
  return { successText, failureText, otherText };
}

type CommandGroup = { kind: "tool_running" | "tools"; key: string; calls: PublicToolCall[] };
type Segment = Exclude<ActivityEntry, { kind: "tool" }> | CommandGroup;

export function completedActivitySummary(segments: readonly Segment[]): string | undefined {
  if (segments.length < 3 || segments[segments.length - 1]?.kind !== "answer") return undefined;
  const calls: PublicToolCall[] = [];
  for (let i = 0; i < segments.length - 1; i++) {
    const segment = segments[i];
    if (segment.kind === "progress") continue;
    if (segment.kind !== "tools") return undefined;
    for (const call of segment.calls) {
      if (call.status !== "success" || call.resultOk !== true || call.approvalId) return undefined;
      calls.push(call);
    }
  }
  if (calls.length < 2) return undefined;
  return summarizeToolGroup(calls).successText || undefined;
}

export function groupActivitySegments({
  entries,
  calls,
  hasAnswerText,
}: {
  entries: readonly ActivityEntry[];
  calls: readonly PublicToolCall[];
  hasAnswerText: boolean;
}): Segment[] {
  const byId = new Map(calls.map((call) => [call.id, call]));
  const approvals = new Set(entries.filter((e) => e.kind === "approval").map((e) => e.callId));
  const segments: Segment[] = [];
  let group: CommandGroup | undefined;
  for (const entry of entries) {
    if (entry.kind !== "tool") {
      group = undefined;
      if (entry.kind !== "answer" || hasAnswerText) segments.push(entry);
      continue;
    }
    const call = byId.get(entry.callId);
    if (!call) continue;
    const running = call.status === "running" || call.status === "approved_pending";
    const kind = running ? "tool_running" : "tools";
    const isolated = approvals.has(call.id) || call.status === "approval" || !!call.approvalId;
    // 并发命令可能逆序完成。只向紧邻的同类组追加，审批前后各自断开。
    if (!group || group.kind !== kind || isolated) {
      group = { kind, key: `group:${call.id}`, calls: [] };
      segments.push(group);
    }
    group.calls.push(call);
    if (isolated) group = undefined;
  }
  if (hasAnswerText && !segments.some((s) => s.kind === "answer")) segments.push(answer);
  return segments;
}

const historyStatus: Record<RunStatus, PublicToolCall["status"]> = {
  completed: "success",
  failed: "error",
  interrupted: "error",
  disconnected: "error",
  cancelled: "stopped",
  paused: "stopped",
  rejected: "denied",
  skipped: "denied",
  running: "running",
};

// 历史只能恢复已保存的工具节点，无法推断阶段说明、裁片或审批的时间位置。
export function buildHistoricalToolRecords(detail?: RunDetail): PublicToolCall[] {
  if (!Array.isArray(detail?.nodes)) return [];
  return detail.nodes
    .filter((node) => node.kind === "tool")
    .map((node) => {
      const name = normalizeToolName(node.name);
      return {
        id: node.node_id,
        name,
        label: toolDisplayName(name),
        status: historyStatus[node.status],
        resultOk: node.status === "completed",
        durationMs:
          Number.isFinite(node.duration_ms) && node.duration_ms >= 0
            ? Math.round(node.duration_ms)
            : undefined,
        locations: [],
        evidenceIds: [],
      };
    });
}

export function deriveStopMessage(input: {
  stopped: boolean;
  stopSavedCheckpoint?: boolean;
  cancelState?: string;
  hasVerifyNotice?: boolean;
}): string | null {
  if (!input.stopped || input.hasVerifyNotice) return null;
  if (input.stopSavedCheckpoint) return "已停止，进度已保存";
  if (input.cancelState === "unconfirmed") return "停止状态未确认，请核对历史";
  return "已停止";
}

export function selectSteeringPrefetchRuns(
  runs: readonly ResearchRun[],
  sessionId: string | undefined,
  limit = 6,
): ResearchRun[] {
  if (!sessionId || limit <= 0) return [];
  return runs
    .filter((row) => row.session_id === sessionId && row.mode === "agent")
    .sort((a, b) => Date.parse(b.started_at) - Date.parse(a.started_at))
    .slice(0, limit);
}

export function toReadOnlySteeringEntries(
  items: readonly SteeringHistoryItem[],
  expectedRunId: string,
  runStatus?: RunStatus,
): SteeringEntry[] {
  const settledRun = runStatus !== undefined && runStatus !== "running";
  const matched = items
    .filter((item) => item.run_id === expectedRunId && typeof item.content === "string")
    .sort((a, b) => a.sequence - b.sequence);

  return matched.map((item) => {
    const status = item.status === "received" && settledRun ? "unapplied" : item.status;
    return {
      key: item.client_id ? `cid:${item.client_id}` : `seq:${item.sequence}`,
      clientId: item.client_id,
      sequence: item.sequence,
      missing_sequence: item.missing_sequence,
      content: item.content,
      status,
      step: status === "applied" ? item.step : null,
    };
  });
}
