/**
 * 独立任务时间线（#16）纯状态推导、公开展现脱敏与单实例目标解析。
 * 约束：
 * - 零运行时相对导入（仅 import type），可直接在 Node 测试中导入验证
 * - 公开进展与审批受限预演严格分离，永不写入 reasoning / arguments / output / 图像载荷 / 密钥
 * - 审批通过（approved=true）不等于已写入，最终结果严格以 tool_result.ok 为准
 */
import type {
  ResearchContext,
  ResearchRun,
  RunDetail,
  RunNode,
  RunStatus,
  ToolLocation,
} from "@/api";
import type { RunStep } from "./runTrace";

type PublicToolCallStatus =
  "running" | "approval" | "approved_pending" | "success" | "denied" | "error" | "stopped";

type ApprovalDecisionState = "pending" | "approved" | "rejected" | "cancelled";

export interface PublicToolCall {
  id: string;
  name: string;
  label: string;
  status: PublicToolCallStatus;
  summary?: string;
  approvalId?: string;
  approvalDecision?: ApprovalDecisionState;
  /** 仅当服务端明确返回 tool_result.ok === true 时为 true */
  resultOk?: boolean;
  errorCode?: string | null;
  /** 仅 read_file 在后端校验通过后公开的整数页码范围 */
  pageStart?: number;
  pageEnd?: number;
  evidenceIds: string[];
  locations: ToolLocation[];
  durationMs?: number;
  observedAt?: number;
}

export interface TimelineStep {
  id: string;
  parents: string[];
  label: string;
  kind: RunNode["kind"] | "unknown";
  toolName?: string;
  status: RunStatus | "unknown";
  /** 简短明确的本地可读状态标签 */
  statusLabel: string;
  reason: string | null;
  reasonLabel: string | null;
  /** 公开脱敏摘要（来自 tool_call / tool_result.summary 或核验摘要） */
  summary?: string;
  /** 受控位置徽标（仅含证据编号与页/行号，不含原文摘录） */
  locationBadges: string[];
  /** 审批与实际执行结果的分离说明，避免把已批准误读为已写入 */
  approvalNote?: string;
  start: number | null;
  duration: number | null;
  tokens: number | null;
  citationSummary?: string;
  quantitySummary?: string;
}

export type InlineTone =
  "running" | "waiting" | "stopping" | "success" | "warning" | "danger" | "neutral";

type TimelineOpenSource = "inline" | "unanswered" | "slash";

export interface TimelineTarget {
  sessionId: string;
  /** 会话内唯一实例键：同轮只能打开一个浮窗 */
  key: string;
  runId?: string;
  assistantId?: string;
  turnId?: string;
  versionId?: string;
  source: TimelineOpenSource;
}

interface TimelineTurnCandidate {
  turnId: string;
  versionId: string;
  assistantId?: string;
  runId?: string;
  live: boolean;
  hasData: boolean;
}

/* ----------------------------------------------------------- whitelists */

const TOOL_LABELS: Record<string, string> = {
  propose_studio: "预演 PDF 改动",
  read_annotations: "读取文件标记",
  list_files: "查看目录",
  search_project: "检索文献",
  read_file: "精读段落",
  run_python: "运行 Python",
  write_note: "写入笔记",
};

const TOOL_ACTIONS: Record<string, string> = {
  propose_studio: "预演活动 PDF 的改动",
  read_annotations: "读取活动文件的标记",
  list_files: "列出项目文献",
  search_project: "检索文献，定位候选证据",
  read_file: "阅读文献片段，核对原文",
  run_python: "在隔离沙箱运行 Python",
  write_note: "新建项目研究笔记",
};

const FAILURE_LABELS: Record<string, string> = {
  no_annotations: "暂无标记，请先圈选需要讨论的位置",
  studio_conflict: "原件、图层或审批版本已变化，未采纳",
  studio_invalid: "无法核对这次改动，未采纳",
  studio_ambiguous: "目标不够明确，请指出页码或标记",
  studio_unsafe: "无法安全展示全部差异，未采纳",
  studio_failed: "未能生成预演，未采纳",
  studio_revoked: "收到追加要求，旧预演已撤销",
  studio_busy: "当前文件正在编辑，请稍后重试",
  invalid_path: "请使用不含路径的笔记文件名",
  user_rejected: "用户已拒绝，未执行",
  approval_revoked: "审批已撤销，未执行",
  steering_cancelled: "因中途纠偏已撤销，未执行",
  timeout: "运行超时",
  sandbox_busy: "沙箱忙，请稍后重试",
  sandbox_unavailable: "离线沙箱不可用",
  execution_failed: "执行失败",
  invalid_input: "工具输入不合要求",
  tool_error: "工具执行失败",
  provider_timeout: "模型响应超时",
  provider_rejected: "模型服务拒绝请求",
  provider_unavailable: "模型服务不可用",
  invalid_request: "请求无效",
  stream_error: "回答流中断",
  over_limit: "超出执行上限",
  no_change: "未产生改动",
  unverified: "未能核实依据",
  insufficient_evidence: "模型判断证据不足",
  no_evidence: "未找到可引用的依据",
  empty_answer: "模型未返回正文",
  missing_citation: "已有证据，回答未引用",
  unknown_citation: "出现未登记的引用编号",
  missing_locator: "引用缺少原文位置",
  missing_inline: "部分引用未在正文标注",
  restart: "服务已重启，计时截至最后快照",
  missing_end: "未收到步骤结束记录",
  producer_cancelled: "生成任务中断",
  local_snapshot: "本机最后快照，服务端终态未知",
  stop_unconfirmed: "已请求停止，尚未收到回执",
  cancelled: "用户停止",
  disconnected: "连接中断",
};

const STATUS_LABELS: Record<RunStatus, string> = {
  running: "进行中",
  completed: "已完成",
  failed: "失败",
  cancelled: "已停止",
  disconnected: "连接中断",
  interrupted: "意外中断",
  paused: "已暂停",
  rejected: "已拒绝",
  skipped: "已跳过",
};

const KIND_LABELS: Record<RunNode["kind"], string> = {
  run: "研究过程",
  prepare: "准备上下文",
  model: "模型生成",
  tool: "工具调用",
  approval: "人工确认",
  compression: "压缩上下文",
  verification: "核查依据",
  retrieval: "检索文献",
  save: "保存回答",
  agent: "协作助手",
};

const MODE_TITLES: Record<ResearchRun["mode"], string> = {
  agent: "研究过程",
  rag: "检索过程",
  chat: "回答过程",
};

const CREDENTIAL_PATTERN =
  /(?:sk-[a-zA-Z0-9_-]{8,}|Bearer\s+\S+|api[_-]?key\s*[:=]\s*\S+|password\s*[:=]\s*\S+|secret\s*[:=]\s*\S+|-----BEGIN\s+[A-Z ]+PRIVATE KEY-----|data:image\/[a-zA-Z0-9.+-]+;base64,)/i;

const EVIDENCE_ID_PATTERN = /^E\d{1,4}$/;
const FILE_ID_PATTERN = /^[a-f0-9]{12}$/i;
const APPROVAL_ID_PATTERN = /^apr_[a-f0-9]{32}$/;
const MAX_PUBLIC_PAGE = 100_000;

function extractPublicPageRange(
  name: string,
  record: Record<string, unknown>,
): { pageStart?: number; pageEnd?: number } {
  if (name !== "read_file") return {};
  const rawStart = record.page_start;
  const rawEnd = record.page_end;
  let pageStart: number | undefined;
  let pageEnd: number | undefined;
  if (rawStart !== undefined) {
    if (
      typeof rawStart !== "number" ||
      !Number.isInteger(rawStart) ||
      rawStart < 1 ||
      rawStart > MAX_PUBLIC_PAGE
    ) {
      return {};
    }
    pageStart = rawStart;
  }
  if (rawEnd !== undefined) {
    if (
      typeof rawEnd !== "number" ||
      !Number.isInteger(rawEnd) ||
      rawEnd < 1 ||
      rawEnd > MAX_PUBLIC_PAGE
    ) {
      return {};
    }
    pageEnd = rawEnd;
  }
  if (pageStart !== undefined && pageEnd !== undefined && pageStart > pageEnd) {
    return {};
  }
  return {
    ...(pageStart !== undefined ? { pageStart } : {}),
    ...(pageEnd !== undefined ? { pageEnd } : {}),
  };
}

export function normalizeToolName(raw: unknown): string {
  return typeof raw === "string" && Object.hasOwn(TOOL_LABELS, raw) ? raw : "unknown";
}

export function toolDisplayName(name: string): string {
  return Object.hasOwn(TOOL_LABELS, name) ? TOOL_LABELS[name] : "核验步骤";
}

export function modeTitle(mode?: ResearchRun["mode"]): string {
  return mode && Object.hasOwn(MODE_TITLES, mode) ? MODE_TITLES[mode] : "研究过程";
}

/** 仅允许短小、干净的公开摘要进入界面或复制文本；阻断凭据、图像载荷与原始 JSON */
export function sanitizePublicText(raw: unknown, maxLength = 140): string | undefined {
  if (typeof raw !== "string") return undefined;
  const compact = raw.replace(/\s+/g, " ").trim();
  if (!compact) return undefined;
  if (CREDENTIAL_PATTERN.test(compact)) return undefined;
  if (
    (compact.startsWith("{") && compact.endsWith("}")) ||
    (compact.startsWith("[") && compact.endsWith("]"))
  ) {
    return undefined;
  }
  return compact.length > maxLength ? `${compact.slice(0, maxLength - 1)}…` : compact;
}

function sanitizeEvidenceIds(raw: unknown): string[] {
  if (!Array.isArray(raw)) return [];
  const seen = new Set<string>();
  const out: string[] = [];
  for (const item of raw) {
    if (typeof item !== "string") continue;
    const normalized = item.trim().toUpperCase();
    if (EVIDENCE_ID_PATTERN.test(normalized) && !seen.has(normalized)) {
      seen.add(normalized);
      out.push(normalized);
    }
    if (out.length >= 16) break;
  }
  return out;
}

export function sanitizeLocations(raw: unknown, allowedIds?: readonly string[]): ToolLocation[] {
  if (!Array.isArray(raw)) return [];
  const allow = allowedIds && allowedIds.length > 0 ? new Set(allowedIds) : null;
  const seen = new Set<string>();
  const out: ToolLocation[] = [];
  for (const item of raw) {
    if (!item || typeof item !== "object") continue;
    const rec = item as Record<string, unknown>;
    const rawId = typeof rec.evidence_id === "string" ? rec.evidence_id.trim().toUpperCase() : "";
    const fileId = typeof rec.file_id === "string" ? rec.file_id.trim() : "";
    if (!EVIDENCE_ID_PATTERN.test(rawId) || !FILE_ID_PATTERN.test(fileId)) continue;
    if (allow && !allow.has(rawId)) continue;
    if (seen.has(rawId)) continue;
    seen.add(rawId);
    const loc: ToolLocation = { evidence_id: rawId, file_id: fileId };
    if (
      typeof rec.parse_revision === "number" &&
      Number.isInteger(rec.parse_revision) &&
      rec.parse_revision >= 0
    ) {
      loc.parse_revision = rec.parse_revision;
    }
    if (typeof rec.page === "number" && Number.isInteger(rec.page) && rec.page > 0) {
      loc.page = rec.page;
    }
    if (
      typeof rec.line_start === "number" &&
      Number.isInteger(rec.line_start) &&
      rec.line_start >= 0
    ) {
      loc.line_start = rec.line_start;
    }
    if (typeof rec.line_end === "number" && Number.isInteger(rec.line_end) && rec.line_end >= 0) {
      loc.line_end = rec.line_end;
    }
    out.push(loc);
    if (out.length >= 12) break;
  }
  return out;
}

export function formatLocationBadges(
  locations: readonly ToolLocation[],
  evidenceIds: readonly string[] = [],
  limit = 4,
): string[] {
  const byId = new Map<string, ToolLocation>();
  for (const loc of locations) byId.set(loc.evidence_id, loc);
  const orderedIds = evidenceIds.length > 0 ? evidenceIds : locations.map((loc) => loc.evidence_id);
  const unique = [...new Set(orderedIds)];
  const badges: string[] = [];
  for (const id of unique.slice(0, limit)) {
    const loc = byId.get(id);
    if (!loc) {
      badges.push(id);
      continue;
    }
    const parts = [id];
    if (loc.page !== undefined) parts.push(`第 ${loc.page} 页`);
    if (
      loc.line_start !== undefined &&
      loc.line_end !== undefined &&
      loc.line_end >= loc.line_start
    ) {
      const from = loc.line_start + 1;
      const to = loc.line_end + 1;
      parts.push(from === to ? `第 ${from} 行` : `第 ${from}–${to} 行`);
    }
    badges.push(parts.join(" · "));
  }
  if (unique.length > limit) {
    badges.push(`等 ${unique.length} 处`);
  }
  return badges;
}

function validDuration(raw: unknown): number | undefined {
  return typeof raw === "number" && Number.isFinite(raw) && raw >= 0 && raw <= 86_400_000
    ? Math.round(raw)
    : undefined;
}

function validFailureCode(raw: unknown): string | null {
  return typeof raw === "string" && Object.hasOwn(FAILURE_LABELS, raw) ? raw : null;
}

function cleanActionHeadline(summary: string | undefined, fallback: string): string {
  if (!summary) return fallback;
  return summary.replace(/^(?:进行中|已完成)[：:]\s*/, "").trim() || fallback;
}

/* ------------------------------------------- public tool event reducer */

/**
 * 纯状态归约：按 call_id / approval_id 聚合去重公开工具进展。
 * 绝不读取 reasoning、arguments、preview、output 或未知载荷；
 * approval_resolved(approved=true) 只进入 approved_pending，等待 tool_result.ok 才证实成功。
 */
export function applyPublicToolEvent(
  calls: readonly PublicToolCall[],
  event: unknown,
  now: number = Date.now(),
): PublicToolCall[] {
  if (!event || typeof event !== "object") return [...calls];
  const record = event as Record<string, unknown>;
  const type = record.type;

  if (type === "tool_call") {
    const callId =
      typeof record.call_id === "string" && record.call_id.trim() ? record.call_id : "";
    if (!callId) return [...calls];
    const name = normalizeToolName(record.name);
    const label = toolDisplayName(name);
    const pageRange = extractPublicPageRange(name, record);
    const summary =
      sanitizePublicText(record.summary) ??
      (Object.hasOwn(TOOL_ACTIONS, name)
        ? `进行中：${TOOL_ACTIONS[name]}`
        : "进行中：核验工具请求");
    const index = calls.findIndex((item) => item.id === callId);
    if (index === -1) {
      return [
        ...calls,
        {
          id: callId,
          name,
          label,
          status: "running",
          summary,
          ...pageRange,
          evidenceIds: [],
          locations: [],
          observedAt: now,
        },
      ];
    }
    const existing = calls[index];
    // 已有终态结果或待审批状态时不被重复 tool_call 倒退
    if (
      existing.status === "success" ||
      existing.status === "error" ||
      existing.status === "denied"
    ) {
      return [...calls];
    }
    const next = [...calls];
    next[index] = {
      ...existing,
      name: existing.name === "unknown" ? name : existing.name,
      label: existing.name === "unknown" ? label : existing.label,
      pageStart: existing.pageStart ?? pageRange.pageStart,
      pageEnd: existing.pageEnd ?? pageRange.pageEnd,
      summary: existing.status === "approval" ? existing.summary : summary,
      observedAt: existing.observedAt ?? now,
    };
    return next;
  }

  if (type === "approval_required") {
    const callId =
      typeof record.call_id === "string" && record.call_id.trim() ? record.call_id : "";
    const rawApprovalId = typeof record.approval_id === "string" ? record.approval_id.trim() : "";
    const approvalId = APPROVAL_ID_PATTERN.test(rawApprovalId)
      ? rawApprovalId
      : rawApprovalId || undefined;
    if (!callId && !approvalId) return [...calls];
    const name = normalizeToolName(record.tool);
    const label = toolDisplayName(name);
    const index = calls.findIndex(
      (item) => (callId && item.id === callId) || (approvalId && item.approvalId === approvalId),
    );
    const nextItem: PublicToolCall = {
      id: callId || `approval_${approvalId}`,
      name,
      label,
      status: "approval",
      summary: `等待确认：${label}`,
      approvalId,
      approvalDecision: "pending",
      evidenceIds: [],
      locations: [],
      observedAt: now,
    };
    if (index === -1) return [...calls, nextItem];
    const existing = calls[index];
    const next = [...calls];
    next[index] = {
      ...existing,
      name: existing.name === "unknown" ? name : existing.name,
      label: existing.name === "unknown" ? label : existing.label,
      status: "approval",
      summary: `等待确认：${existing.name === "unknown" ? label : existing.label}`,
      approvalId: approvalId ?? existing.approvalId,
      approvalDecision: "pending",
      observedAt: existing.observedAt ?? now,
    };
    return next;
  }

  if (type === "approval_resolved") {
    const callId =
      typeof record.call_id === "string" && record.call_id.trim() ? record.call_id : "";
    const approvalId = typeof record.approval_id === "string" ? record.approval_id.trim() : "";
    const approved = record.approved === true;
    const index = calls.findIndex(
      (item) => (approvalId && item.approvalId === approvalId) || (callId && item.id === callId),
    );
    if (index === -1) {
      if (!callId && !approvalId) return [...calls];
      const name = normalizeToolName(record.tool);
      const label = toolDisplayName(name);
      return [
        ...calls,
        {
          id: callId || `approval_${approvalId}`,
          name,
          label,
          status: approved ? "approved_pending" : "denied",
          summary: approved ? "已确认审批，等待执行结果" : "已拒绝，未执行",
          approvalId: approvalId || undefined,
          approvalDecision: approved ? "approved" : "rejected",
          resultOk: approved ? undefined : false,
          evidenceIds: [],
          locations: [],
          observedAt: now,
        },
      ];
    }
    const existing = calls[index];
    const next = [...calls];
    // 如果 tool_result 已先行到达，不覆盖真实执行结果，只补齐审批裁决标记
    if (existing.resultOk !== undefined) {
      next[index] = {
        ...existing,
        approvalId: approvalId || existing.approvalId,
        approvalDecision: approved ? "approved" : "rejected",
      };
      return next;
    }
    next[index] = {
      ...existing,
      approvalId: approvalId || existing.approvalId,
      approvalDecision: approved ? "approved" : "rejected",
      status: approved ? "approved_pending" : "denied",
      summary: approved ? "已确认审批，等待执行结果" : "已拒绝，未执行",
      resultOk: approved ? undefined : false,
    };
    return next;
  }

  if (type === "tool_result") {
    const callId =
      typeof record.call_id === "string" && record.call_id.trim() ? record.call_id : "";
    if (!callId) return [...calls];
    const name = normalizeToolName(record.name);
    const label = toolDisplayName(name);
    const ok = record.ok === true && name !== "unknown";
    const errorCode = ok ? null : (validFailureCode(record.error) ?? "tool_error");
    const evidenceIds = ok ? sanitizeEvidenceIds(record.evidence_ids) : [];
    const locations = ok ? sanitizeLocations(record.locations, evidenceIds) : [];
    const durationMs = validDuration(record.duration_ms);
    const index = calls.findIndex((item) => item.id === callId);
    const existing = index === -1 ? undefined : calls[index];

    const rejected =
      !ok &&
      (errorCode === "user_rejected" ||
        existing?.status === "denied" ||
        existing?.approvalDecision === "rejected");
    const status: PublicToolCallStatus = ok ? "success" : rejected ? "denied" : "error";
    const fallbackSummary = ok
      ? `已完成：${Object.hasOwn(TOOL_ACTIONS, name) ? TOOL_ACTIONS[name] : label}`
      : (errorCode && FAILURE_LABELS[errorCode]) || "执行失败";
    const summary = sanitizePublicText(record.summary) ?? fallbackSummary;

    const updated: PublicToolCall = {
      id: callId,
      name: existing && existing.name !== "unknown" ? existing.name : name,
      label: existing && existing.name !== "unknown" ? existing.label : label,
      status,
      summary,
      approvalId: existing?.approvalId,
      approvalDecision: existing?.approvalDecision,
      resultOk: ok,
      errorCode,
      pageStart: existing?.pageStart,
      pageEnd: existing?.pageEnd,
      evidenceIds,
      locations,
      durationMs: durationMs ?? existing?.durationMs,
      observedAt: existing?.observedAt,
    };
    if (index === -1) return [...calls, updated];
    const next = [...calls];
    next[index] = updated;
    return next;
  }

  // reasoning、reasoning-end 与未知未来事件一律安全忽略，不抛错、不污染状态
  return [...calls];
}

/** 流停止或出错时收尾未完成的工具调用；已批准但未收到 tool_result.ok 的调用绝不标记为已写入 */
export function settlePublicToolCalls(
  calls: readonly PublicToolCall[],
  terminal: "stopped" | "error",
): PublicToolCall[] {
  return calls.map((call) => {
    if (call.status === "success" || call.status === "denied" || call.status === "error") {
      return call;
    }
    if (call.status === "approval") {
      return {
        ...call,
        status: terminal === "stopped" ? "stopped" : "denied",
        approvalDecision: "cancelled",
        resultOk: false,
        summary: terminal === "stopped" ? "已停止，未执行" : "流程中断，未执行",
      };
    }
    if (call.status === "approved_pending") {
      return {
        ...call,
        status: terminal === "stopped" ? "stopped" : "error",
        resultOk: false,
        summary:
          terminal === "stopped"
            ? "已确认审批，但停止前未收到执行结果"
            : "已确认审批，但未收到执行结果",
      };
    }
    return {
      ...call,
      status: terminal === "stopped" ? "stopped" : "error",
      resultOk: false,
      summary: terminal === "stopped" ? "已停止，未完成" : "执行中断",
    };
  });
}

/* --------------------------------------- timeline steps + inline summary */

function statusTextOf(
  kind: TimelineStep["kind"],
  status: TimelineStep["status"],
  reason: string | null,
): string {
  if (reason === "stop_unconfirmed") return "停止中";
  if (kind === "approval") {
    if (status === "running") return "等待确认";
    if (status === "completed") return "已确认审批";
    if (status === "rejected") return "已拒绝";
    if (status === "cancelled") return "已停止";
  }
  if (status === "interrupted" && reason === "timeout") return "已超时";
  return status !== "unknown" && Object.hasOwn(STATUS_LABELS, status)
    ? STATUS_LABELS[status]
    : "状态未知";
}

function approvalOutcomeNote(
  call: PublicToolCall | undefined,
  runEnded: boolean,
): string | undefined {
  if (!call) return undefined;
  if (call.approvalDecision === "pending") return "请在对话内核对预演并确认";
  if (call.approvalDecision === "rejected") return "已拒绝，未执行";
  if (call.approvalDecision === "cancelled") return "审批已中止，未执行";
  if (call.approvalDecision === "approved") {
    if (call.resultOk === true) return "已确认审批并经工具回执完成";
    if (call.resultOk === false) return "已确认审批，但工具未成功执行";
    return runEnded ? "已确认审批，但未收到执行回执" : "已确认审批，等待工具执行结果";
  }
  return undefined;
}

const PUBLIC_TO_RUN_STATUS: Record<PublicToolCallStatus, RunStatus> = {
  running: "running",
  approval: "running",
  approved_pending: "running",
  success: "completed",
  denied: "rejected",
  error: "failed",
  stopped: "cancelled",
};

/**
 * 将宿主 trace 步骤与同源公开工具进展合并为统一视图：
 * - 有 RunDetail 时以真实 trace 节点为主干，不虚构步骤，仅按同名顺序补齐公开摘要与受控位置徽标
 * - 无 RunDetail 时仅展示真实观测到的公开工具调用，缺失的开始时间与耗时不补零
 */
export function buildTimelineSteps(input: {
  traceSteps: readonly RunStep[];
  detail?: RunDetail;
  calls?: readonly PublicToolCall[];
  now: number | null;
  live: boolean;
}): TimelineStep[] {
  const { traceSteps, detail, calls = [], now, live } = input;
  const runEnded = !live && detail?.status !== "running";

  if (detail && traceSteps.length > 0) {
    const nodeById = new Map(detail.nodes.map((node) => [node.node_id, node]));
    // 按工具名排队配对公开摘要与受控位置，避免按任意字符串误配或重复生行
    const toolQueues = new Map<string, PublicToolCall[]>();
    const approvalQueues = new Map<string, PublicToolCall[]>();
    for (const call of calls) {
      const tq = toolQueues.get(call.name) ?? [];
      tq.push(call);
      toolQueues.set(call.name, tq);
      if (call.approvalId || call.approvalDecision) {
        const aq = approvalQueues.get(call.name) ?? [];
        aq.push(call);
        approvalQueues.set(call.name, aq);
      }
    }
    const toolCursor = new Map<string, number>();
    const approvalCursor = new Map<string, number>();

    return traceSteps.map((step) => {
      const rawNode = nodeById.get(step.id);
      const rawName = rawNode?.name ?? "";
      const kind: TimelineStep["kind"] = Object.hasOwn(KIND_LABELS, step.kind)
        ? step.kind
        : "unknown";
      const status: TimelineStep["status"] = Object.hasOwn(STATUS_LABELS, step.status)
        ? step.status
        : "unknown";
      const reason = step.reason && Object.hasOwn(FAILURE_LABELS, step.reason) ? step.reason : null;
      const reasonLabel = reason ? FAILURE_LABELS[reason] : null;

      const isMain = !step.parents.some((id) => nodeById.get(id)?.kind === "agent");
      let paired: PublicToolCall | undefined;
      if (isMain && kind === "tool" && rawName) {
        const idx = toolCursor.get(rawName) ?? 0;
        paired = toolQueues.get(rawName)?.[idx];
        toolCursor.set(rawName, idx + 1);
      } else if (isMain && kind === "approval" && rawName) {
        const idx = approvalCursor.get(rawName) ?? 0;
        paired = approvalQueues.get(rawName)?.[idx];
        approvalCursor.set(rawName, idx + 1);
      }

      const locationBadges = paired
        ? formatLocationBadges(paired.locations, paired.evidenceIds)
        : [];
      const summary =
        kind === "tool"
          ? paired?.summary
          : kind === "approval"
            ? approvalOutcomeNote(paired, runEnded)
            : step.citationSummary;

      let statusLabel = statusTextOf(kind, status, reason);
      if (kind === "tool" && paired?.status === "approved_pending" && status === "running") {
        statusLabel = "已批准，待执行";
      }

      return {
        id: step.id,
        parents: step.parents,
        label: step.label,
        kind,
        toolName: kind === "tool" || kind === "approval" ? normalizeToolName(rawName) : undefined,
        status,
        statusLabel,
        reason,
        reasonLabel,
        summary,
        locationBadges,
        approvalNote:
          kind === "approval" || paired?.approvalDecision
            ? approvalOutcomeNote(paired, runEnded)
            : undefined,
        start: step.start,
        duration: step.duration,
        tokens: step.tokens,
        citationSummary: step.citationSummary,
        quantitySummary: step.quantitySummary,
      };
    });
  }

  return calls.map((call) => {
    const status = PUBLIC_TO_RUN_STATUS[call.status];
    const kind: TimelineStep["kind"] = call.status === "approval" ? "approval" : "tool";
    const reason = call.errorCode ?? null;
    const reasonLabel =
      reason && Object.hasOwn(FAILURE_LABELS, reason) ? FAILURE_LABELS[reason] : null;
    const duration =
      (call.status === "running" ||
        call.status === "approval" ||
        call.status === "approved_pending") &&
      call.observedAt !== undefined &&
      now !== null
        ? Math.max(0, now - call.observedAt)
        : (call.durationMs ?? null);
    const statusLabel =
      call.status === "approved_pending"
        ? "已批准，待执行"
        : call.status === "approval"
          ? "等待确认"
          : statusTextOf(kind, status, reason);
    return {
      id: call.id,
      parents: [],
      label: call.label,
      kind,
      toolName: call.name,
      status,
      statusLabel,
      reason,
      reasonLabel,
      summary: call.summary,
      locationBadges: formatLocationBadges(call.locations, call.evidenceIds),
      approvalNote: approvalOutcomeNote(call, runEnded),
      start: null,
      duration,
      tokens: null,
    };
  });
}

/** 浮窗只展示工具名。相邻成功调用合并，超过三组时保留前两组和最后一组。 */
function toolHeadline(steps: readonly TimelineStep[], calls: readonly PublicToolCall[]): string {
  const groups: { name: string; success: boolean; count: number }[] = [];
  function append(name: string, success: boolean) {
    const previous = groups.at(-1);
    if (success && previous?.success && name !== "unknown" && previous.name === name) {
      previous.count++;
    } else {
      groups.push({ name, success, count: 1 });
    }
  }

  for (const step of steps) {
    if (step.kind === "tool") append(step.toolName ?? "unknown", step.status === "completed");
  }
  if (groups.length > 0) {
    const waiting = steps.find((step) => step.kind === "approval" && step.status === "running");
    if (waiting) append(waiting.toolName ?? "unknown", false);
  } else {
    // 旧记录可能只含阶段节点。没有工具步骤时，保留实际收到的公开调用。
    for (const call of calls) append(call.name, call.status === "success");
  }

  const labels = groups.map(({ name, count }) =>
    count > 1 ? `${toolDisplayName(name)} ×${count}` : toolDisplayName(name),
  );
  if (labels.length > 3) labels.splice(2, labels.length - 3, `+${labels.length - 3} 项`);
  return labels.join(" · ");
}

interface TimelineSummary {
  tone: InlineTone;
  statusLabel: string;
  headline?: string;
}

/** 行内只读状态。仅浮窗提供排好序的步骤，生成标题，不为逐字刷新重建整条时间线。 */
export function deriveTimelineSummary(input: {
  run?: ResearchRun;
  detail?: RunDetail;
  steps?: readonly TimelineStep[];
  calls?: readonly PublicToolCall[];
  live: boolean;
  stopped: boolean;
  stopping?: boolean;
  reconnecting?: boolean;
  needsVerify?: boolean;
}): TimelineSummary {
  const {
    run,
    detail,
    steps,
    calls = [],
    live,
    stopped,
    stopping,
    reconnecting,
    needsVerify,
  } = input;
  const current = detail ?? run;
  const reason = current?.reason;
  const stale = !live && current?.status === "running";

  if (stopping || (stale && stopped) || reason === "stop_unconfirmed") {
    return { tone: "stopping", statusLabel: "停止中", headline: "正在等待服务端确认停止" };
  }
  if (needsVerify) {
    return { tone: "danger", statusLabel: "待核对", headline: "续接边界已失效，请核对历史与进度" };
  }
  if (
    current &&
    (typeof current.status !== "string" || !Object.hasOwn(STATUS_LABELS, current.status))
  ) {
    return { tone: "neutral", statusLabel: "状态未知" };
  }
  if (live && (!current || current.status === "running")) {
    if (reconnecting) {
      return { tone: "warning", statusLabel: "重连中", headline: "连接断开，正在重连补齐输出…" };
    }
    const waiting = calls.find((call) => call.status === "approval");
    const pending = (step: TimelineStep | RunNode) =>
      step.kind === "approval" && step.status === "running";
    const waitingStep = steps?.find(pending);
    if (waiting || waitingStep || (!steps && detail?.nodes.some(pending))) {
      return {
        tone: "waiting",
        statusLabel: "等待确认",
        headline: waiting ? `等待确认 · ${waiting.label}` : waitingStep?.label,
      };
    }
    const running = calls.findLast(
      (call) => call.status === "running" || call.status === "approved_pending",
    );
    if (running?.status === "approved_pending") {
      return {
        tone: "running",
        statusLabel: "已批准",
        headline: `${running.label} · 等待执行结果`,
      };
    }
    const action = running ?? steps?.findLast((step) => step.status === "running");
    return {
      tone: "running",
      statusLabel: "进行中",
      headline: action
        ? cleanActionHeadline(action.summary, action.label)
        : modeTitle(current?.mode),
    };
  }
  if (stale) {
    return {
      tone: "danger",
      statusLabel: "连接中断",
      headline: steps?.length ? `保留 ${steps.length} 步记录，终态未确认` : "连接中断，终态未确认",
    };
  }

  // 无根回执时才从公开调用推断失败，单个工具出错不能覆盖整轮的终态。
  const status =
    current?.status ??
    (stopped
      ? "cancelled"
      : calls.some((call) => call.status === "error")
        ? "failed"
        : "completed");
  const failureCode = validFailureCode(reason);
  const why = failureCode ? FAILURE_LABELS[failureCode] : undefined;
  if (status === "failed") {
    const failed = steps?.findLast((step) => step.status === "failed");
    const cause = why ?? failed?.reasonLabel;
    return {
      tone: "danger",
      statusLabel: "失败",
      headline: failed
        ? `${failed.label}失败${cause ? ` · ${cause}` : ""}`
        : cause || `${modeTitle(current?.mode)}未完成`,
    };
  }
  if (status === "interrupted" || status === "disconnected") {
    const last = steps?.findLast((step) =>
      ["cancelled", "interrupted", "disconnected", "paused"].includes(step.status),
    );
    if (status === "interrupted" && reason === "timeout") {
      return {
        tone: "danger",
        statusLabel: "已超时",
        headline: last ? `超时停在 ${last.label}` : "运行超时，已保留已完成步骤",
      };
    }
    return {
      tone: "danger",
      statusLabel: STATUS_LABELS[status],
      headline: why || (last ? `中断于 ${last.label}` : "运行中断，已保留阶段快照"),
    };
  }
  if (status === "paused") {
    if (reason === "cancelled") {
      return { tone: "neutral", statusLabel: "已停止", headline: "已停止，进度已保存" };
    }
    return {
      tone: "warning",
      statusLabel: "已暂停",
      headline:
        reason === "timeout"
          ? "运行超时，已保存研究断点"
          : reason === "disconnected"
            ? "连接中断后已保存断点"
            : "已保存研究断点",
    };
  }
  if (status === "rejected") {
    return { tone: "warning", statusLabel: "已拒绝", headline: "人工已拒绝执行，原件未修改" };
  }
  if (status === "skipped") return { tone: "neutral", statusLabel: STATUS_LABELS.skipped };
  const trail = steps && toolHeadline(steps, calls);
  if (status === "cancelled") {
    return {
      tone: "neutral",
      statusLabel: "已停止",
      headline: trail
        ? `已停止 · ${trail}`
        : steps?.length
          ? `已停止 · 保留 ${steps.length} 步记录`
          : "已停止，未生成完整步骤",
    };
  }
  return {
    tone: "success",
    statusLabel: "已完成",
    headline: trail || (steps?.length ? `共 ${steps.length} 步` : modeTitle(current?.mode)),
  };
}

/* ------------------------------------------- single-instance targeting */

export function timelineTargetKey(input: {
  runId?: string | null;
  turnId?: string | null;
  versionId?: string | null;
  assistantId?: string | null;
}): string | null {
  if (input.runId) return `run:${input.runId}`;
  if (input.turnId && input.versionId) return `turn:${input.turnId}:${input.versionId}`;
  if (input.assistantId) return `assistant:${input.assistantId}`;
  return null;
}

export function isSameTimelineTarget(a: TimelineTarget | null, b: TimelineTarget | null): boolean {
  if (!a || !b) return false;
  if (a.sessionId !== b.sessionId) return false;
  if (a.key === b.key) return true;
  if (a.runId && b.runId && a.runId === b.runId) return true;
  if (a.turnId && b.turnId && a.versionId && b.versionId) {
    return a.turnId === b.turnId && a.versionId === b.versionId;
  }
  if (a.assistantId && b.assistantId && a.assistantId === b.assistantId) return true;
  return false;
}

/** 严格限定在同一 sessionId 内匹配历史归档 run，防止跨会话串单 */
export function matchArchivedRun(
  rows: readonly ResearchRun[],
  query: {
    sessionId?: string;
    runId?: string | null;
    assistantId?: string | null;
  },
): ResearchRun | undefined {
  const { sessionId, runId, assistantId } = query;
  if (!runId && !assistantId) return undefined;
  return rows.find((row) => {
    if (sessionId && row.session_id !== sessionId) return false;
    if (runId) return row.run_id === runId;
    return Boolean(assistantId && row.assistant_id === assistantId);
  });
}

/** 为 /timeline 命令定位本会话最近一条有效记录：优先在途轮 -> 最近有轨迹的回答 -> 最近归档/中断记录 */
export function resolveLatestTimelineTarget(input: {
  sessionId: string;
  turns: readonly TimelineTurnCandidate[];
  archiveRows: readonly ResearchRun[];
}): TimelineTarget | null {
  const { sessionId, turns, archiveRows } = input;
  if (!sessionId) return null;

  const sessionArchive = archiveRows.filter((row) => row.session_id === sessionId);

  const liveTurn = [...turns].reverse().find((turn) => turn.live);
  if (liveTurn) {
    const key = timelineTargetKey({
      runId: liveTurn.runId,
      turnId: liveTurn.turnId,
      versionId: liveTurn.versionId,
      assistantId: liveTurn.assistantId,
    });
    if (key) {
      return {
        sessionId,
        key,
        runId: liveTurn.runId,
        assistantId: liveTurn.assistantId,
        turnId: liveTurn.turnId,
        versionId: liveTurn.versionId,
        source: "slash",
      };
    }
  }

  for (let i = turns.length - 1; i >= 0; i -= 1) {
    const turn = turns[i];
    const archived = matchArchivedRun(sessionArchive, {
      sessionId,
      runId: turn.runId,
      assistantId: turn.assistantId,
    });
    if (!turn.hasData && !archived) continue;
    const runId = turn.runId ?? archived?.run_id;
    const key = timelineTargetKey({
      runId,
      turnId: turn.turnId,
      versionId: turn.versionId,
      assistantId: turn.assistantId,
    });
    if (key) {
      return {
        sessionId,
        key,
        runId,
        assistantId: turn.assistantId,
        turnId: turn.turnId,
        versionId: turn.versionId,
        source: "slash",
      };
    }
  }

  if (sessionArchive.length > 0) {
    const latest = [...sessionArchive].sort(
      (a, b) => Date.parse(b.started_at) - Date.parse(a.started_at),
    )[0];
    if (latest) {
      return {
        sessionId,
        key: `run:${latest.run_id}`,
        runId: latest.run_id,
        assistantId: latest.assistant_id ?? undefined,
        source: "slash",
      };
    }
  }

  return null;
}

export function isHistoricalReadOnly(input: { live: boolean; status?: RunStatus }): boolean {
  return !input.live || input.status !== "running";
}

export function canDeleteTimelineRun(input: {
  hasArchive: boolean;
  live: boolean;
  run?: ResearchRun;
}): boolean {
  if (!input.hasArchive || input.live || !input.run) return false;
  return input.run.status !== "running";
}

/* ------------------------------------------- sanitized copy text export */

export function shortDuration(ms: number): string {
  if (ms < 1000) return `${Math.round(ms)}ms`;
  if (ms < 60_000) return `${(ms / 1000).toFixed(1)}s`;
  return `${Math.floor(ms / 60_000)}m ${Math.floor((ms % 60_000) / 1000)}s`;
}

/**
 * 复制脱敏过程摘要：仅保留白名单模式、状态、时长、步骤与计数。
 * 绝不输出 reasoning、原始参数、JSON、原文摘录、session_id/run_id 或绝对时间。
 */
export function formatSanitizedCopySummary(input: {
  mode?: ResearchRun["mode"];
  statusLabel: string;
  durationMs: number | null;
  steps: readonly TimelineStep[];
  usageText?: string;
  steeringSummaryLabel?: string;
  team?: ResearchContext["team"];
}): string {
  const lines: string[] = [];
  const head = [
    modeTitle(input.mode),
    input.statusLabel,
    input.durationMs !== null ? shortDuration(input.durationMs) : null,
  ]
    .filter(Boolean)
    .join(" · ");
  lines.push(head);
  if (input.usageText) lines.push(input.usageText);
  if (input.steeringSummaryLabel) {
    const safeSteering = sanitizePublicText(input.steeringSummaryLabel, 100);
    if (safeSteering) lines.push(safeSteering);
  }
  if (input.team) {
    lines.push(`协作助手登记 ${input.team.registered} 条依据`);
  }
  input.steps.forEach((step, index) => {
    const indent = "  ".repeat(Math.min(step.parents.length, 2));
    const parts = [
      `${indent}${index + 1}. ${step.label}`,
      step.statusLabel,
      step.duration !== null ? shortDuration(step.duration) : null,
      step.locationBadges.length > 0 ? `[${step.locationBadges.join(", ")}]` : null,
    ].filter(Boolean);
    lines.push(parts.join(" · "));
    const safeSummary = sanitizePublicText(step.summary, 100);
    if (safeSummary) lines.push(`${indent}   ${safeSummary}`);
  });
  return lines.join("\n");
}
