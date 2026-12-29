/**
 * #102 对话内时间顺序活动流与历史纠偏/停止收口纯逻辑模块。
 * 约束：
 * - 零运行时相对导入（仅 import type），可直接在 Node 测试中导入验证
 * - 不复制第二套运行状态：仅维护事件时间顺序锚点与纯视图归组，工具/审批/追加状态均指向原单一真源
 * - 严格白名单与脱敏：绝不暴露未知命令、原始代码、私有推理、未过滤输出、凭据、路径或图像字节
 * - 计数仅来自已证实动作（tool_result.ok === true），预演/拒绝/失效/断线/已批准未执行一律不计入写入
 */
import type {
  ResearchRun,
  RunDetail,
  RunNode,
  RunStatus,
  SteeringHistoryItem,
  ToolLocation,
} from "@/api";
import type { SteeringEntry } from "./runControl";
import type { PublicToolCall, PublicToolCallStatus } from "./timelineModel";

/* --------------------------------------------------------------- types */

export type ActivityEntry =
  | { kind: "tool"; id: string; callId: string }
  | { kind: "progress"; id: string; callId: string; message: string }
  | { kind: "crop"; id: string; page?: number }
  | { kind: "approval"; id: string; approvalId: string; callId: string }
  | { kind: "steering"; id: string; entryKey: string }
  | { kind: "failure"; id: string; message: string }
  | { kind: "answer"; id: string };

export interface ToolGroupSummary {
  /** 如 "已检索 2 次、已阅读 1 段"，无成功项时为空串 */
  successText: string;
  /** 完整可读汇总，含失败/拒绝/停止计数 */
  fullText: string;
  confirmedCount: number;
  failedCount: number;
  deniedCount: number;
  stoppedCount: number;
  pendingCount: number;
}

export type ActivitySegment =
  | {
      kind: "tool_single";
      /** 稳定键（基于首条 callId），用户手动展开后不因新帧自动收起 */
      key: string;
      call: PublicToolCall;
    }
  | {
      kind: "tool_group";
      key: string;
      calls: PublicToolCall[];
      summary: ToolGroupSummary;
    }
  | {
      kind: "tool_running";
      key: string;
      calls: PublicToolCall[];
      headline: string;
    }
  | {
      kind: "progress";
      key: string;
      callId: string;
      message: string;
    }
  | {
      kind: "crop";
      key: string;
      page?: number;
    }
  | {
      kind: "approval";
      key: string;
      approvalId: string;
      callId: string;
    }
  | {
      kind: "steering";
      key: string;
      entryKey: string;
    }
  | {
      kind: "failure";
      key: string;
      message: string;
    }
  | {
      kind: "answer";
      key: string;
    };

export interface HistoricalToolRecord {
  id: string;
  name: string;
  command: string;
  brief: string;
  status: RunStatus;
  durationMs: number | null;
}

/* ---------------------------------------------------------- whitelists */

const ALLOWED_COMMANDS: Record<string, string> = {
  list_files: "查看目录",
  search_project: "检索文献",
  read_file: "精读段落",
  read_annotations: "读取批注",
  run_python: "沙箱计算",
  write_note: "写入笔记",
  propose_studio: "预演 PDF 改动",
};

const MAX_PUBLIC_PAGE = 100_000;

const UNSAFE_ACTIVITY_TEXT =
  /(?:sk-[a-zA-Z0-9_-]{8,}|Bearer\s+\S+|api[_-]?key\s*[:=]\s*\S+|password\s*[:=]\s*\S+|secret\s*[:=]\s*\S+|-----BEGIN\s+[A-Z ]+PRIVATE KEY-----|data:image\/[a-zA-Z0-9.+-]+;base64,|<think>|reasoning_content|[A-Za-z]:\\|\/Users\/|\/home\/|\/private\/|\/etc\/)/i;

export function isKnownCommand(name: unknown): name is keyof typeof ALLOWED_COMMANDS {
  return typeof name === "string" && Object.hasOwn(ALLOWED_COMMANDS, name);
}

export function normalizeCommandName(name: unknown): string {
  return isKnownCommand(name) ? name : "unknown";
}

export function commandBrief(name: string): string {
  return isKnownCommand(name) ? ALLOWED_COMMANDS[name] : "核验步骤";
}

export function sanitizePageRange(raw: { page_start?: unknown; page_end?: unknown }): {
  pageStart?: number;
  pageEnd?: number;
} {
  const start = raw.page_start;
  const end = raw.page_end;
  let pageStart: number | undefined;
  let pageEnd: number | undefined;
  if (start !== undefined) {
    if (
      typeof start !== "number" ||
      !Number.isInteger(start) ||
      start < 1 ||
      start > MAX_PUBLIC_PAGE
    ) {
      return {};
    }
    pageStart = start;
  }
  if (end !== undefined) {
    if (typeof end !== "number" || !Number.isInteger(end) || end < 1 || end > MAX_PUBLIC_PAGE) {
      return {};
    }
    pageEnd = end;
  }
  if (pageStart !== undefined && pageEnd !== undefined && pageStart > pageEnd) {
    return {};
  }
  return {
    ...(pageStart !== undefined ? { pageStart } : {}),
    ...(pageEnd !== undefined ? { pageEnd } : {}),
  };
}

export function formatReadPageRange(pageStart?: number, pageEnd?: number): string | null {
  if (pageStart === undefined && pageEnd === undefined) return null;
  if (pageStart !== undefined && pageEnd !== undefined) {
    return pageStart === pageEnd ? `第 ${pageStart} 页` : `第 ${pageStart}–${pageEnd} 页`;
  }
  if (pageStart !== undefined) return `第 ${pageStart} 页起`;
  return `至第 ${pageEnd} 页`;
}

export function formatReadPageCompact(pageStart?: number, pageEnd?: number): string | null {
  if (pageStart === undefined && pageEnd === undefined) return null;
  if (pageStart !== undefined && pageEnd !== undefined) {
    return pageStart === pageEnd ? `p.${pageStart}` : `p.${pageStart}-${pageEnd}`;
  }
  if (pageStart !== undefined) return `p.${pageStart}+`;
  return `p.1-${pageEnd}`;
}

export function sanitizeProgressMessage(raw: unknown, maxLength = 240): string | undefined {
  if (typeof raw !== "string") return undefined;
  const compact = raw.replace(/\s+/g, " ").trim();
  if (!compact) return undefined;
  if (UNSAFE_ACTIVITY_TEXT.test(compact)) return undefined;
  if (
    (compact.startsWith("{") && compact.endsWith("}")) ||
    (compact.startsWith("[") && compact.endsWith("]"))
  ) {
    return undefined;
  }
  return compact.length > maxLength ? `${compact.slice(0, maxLength - 1)}…` : compact;
}

export function formatCommandDisplay(
  call: Pick<PublicToolCall, "name" | "pageStart" | "pageEnd">,
): {
  command: string;
  pageCompact: string | null;
  pageLabel: string | null;
  brief: string;
} {
  const safeName = normalizeCommandName(call.name);
  const command = safeName === "unknown" ? "verify_step" : safeName;
  const pageCompact =
    safeName === "read_file" ? formatReadPageCompact(call.pageStart, call.pageEnd) : null;
  const pageLabel =
    safeName === "read_file" ? formatReadPageRange(call.pageStart, call.pageEnd) : null;
  const brief = commandBrief(safeName);
  return { command, pageCompact, pageLabel, brief };
}

/* ----------------------------------------------------- entry appender */

export type ActivityInputEvent =
  | { type: "tool_call"; call_id: string }
  | { type: "tool_result"; call_id: string }
  | { type: "progress"; call_id: string; message: string }
  | { type: "crop_response"; page?: number }
  | { type: "approval_required" | "approval_reverified"; approval_id: string; call_id: string }
  | { type: "steering_entry"; entryKey: string }
  | { type: "failure_boundary"; message: string }
  | { type: "text"; delta: string };

/**
 * 按真实事件到达顺序追加时间线锚点，严格去重：
 * - 同一 call_id 的 tool_call / tool_result 只占原位一行，绝不追加第二条同名操作
 * - trace / reasoning / 未知事件绝不进入活动锚点或触发重分组
 * - progress 按 call_id 去重且做隐私脱敏，绝不拼入正式回答 text
 * - crop_response 每轮至多出现一次，未收到事件绝不伪造
 */
export function appendActivityEvent(
  entries: readonly ActivityEntry[],
  event: ActivityInputEvent,
): ActivityEntry[] {
  if (event.type === "tool_call" || event.type === "tool_result") {
    const callId = typeof event.call_id === "string" ? event.call_id.trim() : "";
    if (!callId) return [...entries];
    if (entries.some((item) => item.kind === "tool" && item.callId === callId)) {
      return [...entries];
    }
    return [...entries, { kind: "tool", id: `tool:${callId}`, callId }];
  }

  if (event.type === "progress") {
    const callId = typeof event.call_id === "string" ? event.call_id.trim() : "";
    const message = sanitizeProgressMessage(event.message);
    if (!callId || !message) return [...entries];
    if (entries.some((item) => item.kind === "progress" && item.callId === callId)) {
      return [...entries];
    }
    return [...entries, { kind: "progress", id: `progress:${callId}`, callId, message }];
  }

  if (event.type === "crop_response") {
    if (entries.some((item) => item.kind === "crop")) {
      return [...entries];
    }
    const page =
      typeof event.page === "number" && Number.isInteger(event.page) && event.page >= 1
        ? event.page
        : undefined;
    return [...entries, { kind: "crop", id: "crop:once", ...(page ? { page } : {}) }];
  }

  if (event.type === "approval_required" || event.type === "approval_reverified") {
    const approvalId = typeof event.approval_id === "string" ? event.approval_id.trim() : "";
    const callId = typeof event.call_id === "string" ? event.call_id.trim() : "";
    if (!approvalId) return [...entries];
    if (entries.some((item) => item.kind === "approval" && item.approvalId === approvalId)) {
      return [...entries];
    }
    return [...entries, { kind: "approval", id: `approval:${approvalId}`, approvalId, callId }];
  }

  if (event.type === "steering_entry") {
    const entryKey = typeof event.entryKey === "string" ? event.entryKey.trim() : "";
    if (!entryKey) return [...entries];
    if (entries.some((item) => item.kind === "steering" && item.entryKey === entryKey)) {
      return [...entries];
    }
    return [...entries, { kind: "steering", id: `steering:${entryKey}`, entryKey }];
  }

  if (event.type === "failure_boundary") {
    const message = sanitizeProgressMessage(event.message, 180);
    if (!message) return [...entries];
    const last = entries.at(-1);
    if (last?.kind === "failure" && last.message === message) return [...entries];
    return [...entries, { kind: "failure", id: `failure:${entries.length}`, message }];
  }

  if (event.type === "text") {
    if (!event.delta) return [...entries];
    if (entries.some((item) => item.kind === "answer")) return [...entries];
    return [...entries, { kind: "answer", id: "answer:main" }];
  }

  return [...entries];
}

/* ----------------------------------------------------- group summaries */

const CONFIRMED_CATEGORY_ORDER = [
  "list_files",
  "search_project",
  "read_file",
  "read_annotations",
  "run_python",
  "write_note",
  "propose_studio",
  "unknown",
] as const;

function formatCategoryCount(name: string, count: number): string {
  switch (name) {
    case "list_files":
      return count === 1 ? "已查看目录" : `已查看目录 ${count} 次`;
    case "search_project":
      return `已检索 ${count} 次`;
    case "read_file":
      return `已阅读 ${count} 段`;
    case "read_annotations":
      return count === 1 ? "已读取批注" : `已读批注 ${count} 次`;
    case "run_python":
      return `已运行计算 ${count} 次`;
    case "write_note":
      return `已写入 ${count} 篇笔记`;
    case "propose_studio":
      return `已应用 ${count} 组改动`;
    default:
      return `已核验 ${count} 次`;
  }
}

/**
 * 统计一组已完成工具的真实计数：
 * - 仅 tool_result.ok === true 且 status === "success" 计入已证实动作
 * - 预演待审、已批准未回执、拒绝、失效、断线、停止、失败一律不计入写入或成功次数
 * - 失败数永远显式输出，绝不隐藏
 */
export function summarizeToolGroup(calls: readonly PublicToolCall[]): ToolGroupSummary {
  const confirmedByKind = new Map<string, number>();
  let confirmedCount = 0;
  let failedCount = 0;
  let deniedCount = 0;
  let stoppedCount = 0;
  let pendingCount = 0;

  for (const call of calls) {
    if (call.status === "success" && call.resultOk === true && isKnownCommand(call.name)) {
      confirmedCount += 1;
      confirmedByKind.set(call.name, (confirmedByKind.get(call.name) ?? 0) + 1);
    } else if (call.status === "error") {
      failedCount += 1;
    } else if (call.status === "denied") {
      deniedCount += 1;
    } else if (call.status === "stopped") {
      stoppedCount += 1;
    } else {
      pendingCount += 1;
    }
  }

  const successParts: string[] = [];
  for (const kind of CONFIRMED_CATEGORY_ORDER) {
    const count = confirmedByKind.get(kind) ?? 0;
    if (count > 0) successParts.push(formatCategoryCount(kind, count));
  }
  const successText = successParts.join("、");

  const tailParts: string[] = [];
  if (failedCount > 0) tailParts.push(`${failedCount} 个失败`);
  if (deniedCount > 0) tailParts.push(`${deniedCount} 个未执行`);
  if (stoppedCount > 0) tailParts.push(`${stoppedCount} 个已停止`);
  if (
    pendingCount > 0 &&
    confirmedCount === 0 &&
    failedCount === 0 &&
    deniedCount === 0 &&
    stoppedCount === 0
  ) {
    tailParts.push(`${pendingCount} 条待完成`);
  }

  const fullText =
    [successText, ...tailParts].filter(Boolean).join(" · ") || `已处理 ${calls.length} 条命令`;

  return {
    successText,
    fullText,
    confirmedCount,
    failedCount,
    deniedCount,
    stoppedCount,
    pendingCount,
  };
}

function isActiveToolStatus(status: PublicToolCallStatus): boolean {
  return status === "running" || status === "approved_pending";
}

function formatRunningHeadline(calls: readonly PublicToolCall[]): string {
  if (calls.length === 1) {
    const { command, pageCompact } = formatCommandDisplay(calls[0]);
    return pageCompact ? `正在运行 ${command} ${pageCompact}` : `正在运行 ${command}`;
  }
  const names = calls.slice(0, 2).map((call) => {
    const { command, pageCompact } = formatCommandDisplay(call);
    return pageCompact ? `${command} ${pageCompact}` : command;
  });
  const more = calls.length > 2 ? ` 等` : "";
  return `正在运行 ${calls.length} 条命令  ${names.join("、")}${more}`;
}

/* ----------------------------------------------------- segment builder */

/**
 * 将时间顺序锚点按硬边界分组：
 * - 绝不跨 progress / crop / approval / steering / failure / answer 合并工具组
 * - 关联审批卡的 tool 不混入前置/后置常规工具组，保证审批按时间插入组间且不混淆未写入状态
 * - 进行中的命令实时独立展示在当前组尾，已完成的同组前序命令保持稳定 key（基于首条 callId），展开后不自动合上
 */
export function groupActivitySegments(input: {
  entries: readonly ActivityEntry[];
  calls: readonly PublicToolCall[];
  approvalCallIds?: ReadonlySet<string>;
  hasAnswerText: boolean;
}): ActivitySegment[] {
  const { entries, calls, hasAnswerText } = input;
  const callById = new Map(calls.map((call) => [call.id, call]));

  const approvalCalls = new Set<string>(input.approvalCallIds ?? []);
  for (const entry of entries) {
    if (entry.kind === "approval" && entry.callId) {
      approvalCalls.add(entry.callId);
    }
  }

  const segments: ActivitySegment[] = [];
  let toolBuffer: PublicToolCall[] = [];

  function flushTools() {
    if (toolBuffer.length === 0) return;
    // 将连续块分成已收尾前段 + 正在运行尾段（或交错活跃项）
    const settled: PublicToolCall[] = [];
    const active: PublicToolCall[] = [];
    for (const call of toolBuffer) {
      if (isActiveToolStatus(call.status)) {
        active.push(call);
      } else {
        settled.push(call);
      }
    }
    if (settled.length === 1) {
      segments.push({
        kind: "tool_single",
        key: `group:${settled[0].id}`,
        call: settled[0],
      });
    } else if (settled.length > 1) {
      segments.push({
        kind: "tool_group",
        key: `group:${settled[0].id}`,
        calls: settled,
        summary: summarizeToolGroup(settled),
      });
    }
    if (active.length > 0) {
      segments.push({
        kind: "tool_running",
        key: `running:${active[0].id}`,
        calls: active,
        headline: formatRunningHeadline(active),
      });
    }
    toolBuffer = [];
  }

  let answerPlaced = false;

  for (const entry of entries) {
    if (entry.kind === "tool") {
      const call = callById.get(entry.callId);
      if (!call) continue;
      if (approvalCalls.has(call.id) || call.status === "approval") {
        // 涉及审批的动作独立成边界，绝不混入前置只读工具组
        flushTools();
        if (isActiveToolStatus(call.status)) {
          segments.push({
            kind: "tool_running",
            key: `running:${call.id}`,
            calls: [call],
            headline: formatRunningHeadline([call]),
          });
        } else {
          segments.push({
            kind: "tool_single",
            key: `group:${call.id}`,
            call,
          });
        }
        continue;
      }
      toolBuffer.push(call);
      continue;
    }

    flushTools();

    if (entry.kind === "progress") {
      segments.push({
        kind: "progress",
        key: entry.id,
        callId: entry.callId,
        message: entry.message,
      });
    } else if (entry.kind === "crop") {
      segments.push({
        kind: "crop",
        key: entry.id,
        page: entry.page,
      });
    } else if (entry.kind === "approval") {
      segments.push({
        kind: "approval",
        key: entry.id,
        approvalId: entry.approvalId,
        callId: entry.callId,
      });
    } else if (entry.kind === "steering") {
      segments.push({
        kind: "steering",
        key: entry.id,
        entryKey: entry.entryKey,
      });
    } else if (entry.kind === "failure") {
      segments.push({
        kind: "failure",
        key: entry.id,
        message: entry.message,
      });
    } else if (entry.kind === "answer") {
      if (hasAnswerText) {
        answerPlaced = true;
        segments.push({ kind: "answer", key: entry.id });
      }
    }
  }

  flushTools();

  if (hasAnswerText && !answerPlaced) {
    segments.push({ kind: "answer", key: "answer:main" });
  }

  return segments;
}

/* ------------------------------------------- historical & stop helpers */

/**
 * 持久历史无完整事件顺序：只从已保存的 RunDetail.nodes 提取可证实的 tool 节点，
 * 绝不编造中间 progress 段落、图像记录或待审审批卡。
 */
export function buildHistoricalToolRecords(detail: RunDetail | undefined): HistoricalToolRecord[] {
  if (!detail || !Array.isArray(detail.nodes)) return [];
  const out: HistoricalToolRecord[] = [];
  for (const node of detail.nodes as readonly RunNode[]) {
    if (node.kind !== "tool") continue;
    const safeName = normalizeCommandName(node.name);
    out.push({
      id: node.node_id,
      name: safeName,
      command: safeName === "unknown" ? "verify_step" : safeName,
      brief: commandBrief(safeName),
      status: node.status,
      durationMs:
        typeof node.duration_ms === "number" &&
        Number.isFinite(node.duration_ms) &&
        node.duration_ms >= 0
          ? Math.round(node.duration_ms)
          : null,
    });
  }
  return out;
}

/** 将历史可证实工具记录转为紧凑汇总文本，失败始终可见 */
export function summarizeHistoricalTools(records: readonly HistoricalToolRecord[]): {
  text: string;
  failedCount: number;
} {
  if (records.length === 0) return { text: "", failedCount: 0 };
  const pseudoCalls: PublicToolCall[] = records.map((rec) => ({
    id: rec.id,
    name: rec.name,
    label: rec.brief,
    status:
      rec.status === "completed"
        ? "success"
        : rec.status === "rejected"
          ? "denied"
          : rec.status === "cancelled"
            ? "stopped"
            : rec.status === "failed" ||
                rec.status === "interrupted" ||
                rec.status === "disconnected"
              ? "error"
              : "stopped",
    resultOk: rec.status === "completed" ? true : false,
    evidenceIds: [],
    locations: [] as ToolLocation[],
    durationMs: rec.durationMs ?? undefined,
  }));
  const summary = summarizeToolGroup(pseudoCalls);
  return { text: summary.fullText, failedCount: summary.failedCount };
}

/**
 * 单一去重停止文案：
 * - 合成一句，绝不在同轮重复出现多次“已停止”或“进度已保存”
 * - 仅在服务端明确确认存在断点（paused + cancelled）时才提示“进度已保存”
 */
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

/**
 * 刷新后受控预取最近 N 条本会话 agent 运行以取回历史纠偏，避免全历史 N+1 请求。
 * 严格限定 session_id 与 mode === "agent"。
 */
export function selectSteeringPrefetchRuns(
  runs: readonly ResearchRun[],
  sessionId: string | undefined,
  limit = 6,
): ResearchRun[] {
  if (!sessionId || limit <= 0) return [];
  return [...runs]
    .filter((row) => row.session_id === sessionId && row.mode === "agent")
    .sort((a, b) => Date.parse(b.started_at) - Date.parse(a.started_at))
    .slice(0, limit);
}

/**
 * 将 GET /api/sessions/{sid}/runs/{rid}/steer 返回项投影为严格只读的历史纠偏条目：
 * - 严格按 expectedRunId 过滤，防止切轮串数据
 * - 已结束的运行若仍有停在 received 的条目，落为 unapplied，绝不把缺失展示为已采用
 */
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
    const status =
      item.status === "applied"
        ? "applied"
        : item.status === "unapplied"
          ? "unapplied"
          : settledRun
            ? "unapplied"
            : "received";
    return {
      key: item.client_id ? `cid:${item.client_id}` : `seq:${item.sequence}`,
      clientId: item.client_id,
      sequence: item.sequence,
      content: item.content,
      status,
      step: status === "applied" ? item.step : null,
    };
  });
}
