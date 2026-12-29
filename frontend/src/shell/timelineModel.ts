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

export type PublicToolCallStatus =
  "running" | "approval" | "approved_pending" | "success" | "denied" | "error" | "stopped";

export type ApprovalDecisionState = "pending" | "approved" | "rejected" | "cancelled";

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
  /** 明确标记该工具是否经 tool_result.ok 证实生效 */
  resultOk?: boolean;
  start: number | null;
  duration: number | null;
  tokens: number | null;
  citationSummary?: string;
  quantitySummary?: string;
}

export type InlineTone =
  "running" | "waiting" | "stopping" | "success" | "warning" | "danger" | "neutral";

/** 回答流内精简工具进展条目：保留公共工具名、简短受控用途与结果，相邻重复可合并 */
export interface InlineToolTrailItem {
  key: string;
  name: string;
  label: string;
  count: number;
  purpose: string;
  outcome: PublicToolCallStatus;
}

export interface InlineToolTrail {
  items: InlineToolTrailItem[];
  visible: InlineToolTrailItem[];
  overflowCount: number;
  overflowNames: string[];
  headline: string;
}

export interface InlineRunSummary {
  tone: InlineTone;
  statusLabel: string;
  headline: string;
  toolTrail: InlineToolTrail;
  evidenceBadges: string[];
  durationMs: number | null;
  stepCount: number;
  readOnly: boolean;
}

export type TimelineOpenSource = "inline" | "unanswered" | "slash";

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

export interface TimelineTurnCandidate {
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

export function sanitizeEvidenceIds(raw: unknown): string[] {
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

      let paired: PublicToolCall | undefined;
      if (kind === "tool" && rawName) {
        const idx = toolCursor.get(rawName) ?? 0;
        paired = toolQueues.get(rawName)?.[idx];
        toolCursor.set(rawName, idx + 1);
      } else if (kind === "approval" && rawName) {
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
        resultOk: paired?.resultOk,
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
      resultOk: call.resultOk,
      start: null,
      duration,
      tokens: null,
    };
  });
}

const TOOL_SHORT_PURPOSE: Record<string, string> = {
  propose_studio: "生成改动预演",
  read_annotations: "读取活动文件标记",
  list_files: "确认可用来源",
  search_project: "定位候选证据",
  read_file: "核对原文",
  run_python: "沙箱计算",
  write_note: "保存研究笔记",
};

function stepOutcomeOf(step: TimelineStep): PublicToolCallStatus {
  if (step.kind === "approval" && step.status === "running") return "approval";
  if (step.statusLabel === "已批准，待执行") return "approved_pending";
  if (step.status === "running") return "running";
  if (step.status === "completed") return "success";
  if (step.status === "rejected") return "denied";
  if (step.status === "cancelled") return "stopped";
  return "error";
}

function briefToolPurpose(input: {
  name: string;
  outcome: PublicToolCallStatus;
  summary?: string;
  reasonLabel?: string | null;
  locationCount?: number;
  resultOk?: boolean;
}): string {
  const { name, outcome, summary, reasonLabel, locationCount = 0, resultOk } = input;
  if (outcome === "approval") return "等待确认";
  if (outcome === "approved_pending") return "已批准，待回执";
  if (outcome === "denied") return "未采纳";
  if (outcome === "stopped") return "已停止";
  if (outcome === "error") {
    if (reasonLabel) return reasonLabel.length > 18 ? `${reasonLabel.slice(0, 17)}…` : reasonLabel;
    return "未完成";
  }
  if (outcome === "running") {
    return Object.hasOwn(TOOL_SHORT_PURPOSE, name) ? TOOL_SHORT_PURPOSE[name] : "核验请求";
  }
  // success
  if (name === "propose_studio") {
    if (resultOk === false) return "未写入";
    const partialMatch = summary?.match(/（(\d+\/\d+)）/);
    if (partialMatch) return `采纳 ${partialMatch[1]} 项`;
    return "已采纳";
  }
  if (name === "read_annotations") {
    return "已读取标记";
  }
  if (name === "list_files") {
    const countMatch = summary?.match(/共\s*(\d+)\s*篇/);
    return countMatch ? `共 ${countMatch[1]} 篇` : "确认可用来源";
  }
  if (name === "search_project" || name === "read_file") {
    const countMatch = summary?.match(/共\s*(\d+)\s*条/);
    if (countMatch) return `共 ${countMatch[1]} 条`;
    if (locationCount > 0) return `${locationCount} 处依据`;
    return name === "search_project" ? "定位候选证据" : "核对原文";
  }
  if (name === "run_python") return "计算完成";
  if (name === "write_note") return "已保存笔记";
  return "已完成";
}

/**
 * 汇总对话流内可见的简短公共工具轨迹（#16）：
 * - 仅使用真实观测到的工具步骤，绝不臆造步骤或暴露原始 JSON / 正文 / 推理
 * - 相邻重复且均已完成的同类工具合并（如「查看目录 ×2」），不同工具保留顺序
 * - 过多时保留首段与最新一步，其余简洁折叠计数
 */
export function summarizeInlineToolTrail(input: {
  steps: readonly TimelineStep[];
  calls?: readonly PublicToolCall[];
  maxVisible?: number;
}): InlineToolTrail {
  const { steps, calls = [], maxVisible = 3 } = input;

  interface RawToolEntry {
    id: string;
    name: string;
    label: string;
    outcome: PublicToolCallStatus;
    purpose: string;
  }

  const rawEntries: RawToolEntry[] = [];
  const toolSteps = steps.filter((step) => step.kind === "tool");
  const waitingApprovalStep = steps.find(
    (step) => step.kind === "approval" && step.status === "running",
  );

  if (toolSteps.length > 0) {
    for (const step of toolSteps) {
      const name = step.toolName ?? "unknown";
      const outcome = stepOutcomeOf(step);
      rawEntries.push({
        id: step.id,
        name,
        label: toolDisplayName(name),
        outcome,
        purpose: briefToolPurpose({
          name,
          outcome,
          summary: step.summary,
          reasonLabel: step.reasonLabel,
          locationCount: step.locationBadges.length,
          resultOk: step.resultOk,
        }),
      });
    }
    if (waitingApprovalStep && !rawEntries.some((entry) => entry.outcome === "approval")) {
      const name = waitingApprovalStep.toolName ?? "unknown";
      rawEntries.push({
        id: waitingApprovalStep.id,
        name,
        label: toolDisplayName(name),
        outcome: "approval",
        purpose: "等待确认",
      });
    }
  } else if (calls.length > 0) {
    for (const call of calls) {
      const reasonLabel =
        call.errorCode && Object.hasOwn(FAILURE_LABELS, call.errorCode)
          ? FAILURE_LABELS[call.errorCode]
          : null;
      rawEntries.push({
        id: call.id,
        name: call.name,
        label: call.label,
        outcome: call.status,
        purpose: briefToolPurpose({
          name: call.name,
          outcome: call.status,
          summary: call.summary,
          reasonLabel,
          locationCount: call.locations.length || call.evidenceIds.length,
          resultOk: call.resultOk,
        }),
      });
    }
  }

  // 合并相邻重复的已完成同类工具；进行中、等待确认或失败步骤保持独立可见
  const merged: InlineToolTrailItem[] = [];
  for (const entry of rawEntries) {
    const prev = merged.at(-1);
    if (
      prev &&
      prev.name === entry.name &&
      prev.name !== "unknown" &&
      prev.outcome === "success" &&
      entry.outcome === "success"
    ) {
      prev.count += 1;
      prev.purpose = Object.hasOwn(TOOL_SHORT_PURPOSE, entry.name)
        ? TOOL_SHORT_PURPOSE[entry.name]
        : entry.purpose;
    } else {
      merged.push({
        key: `${entry.id}:${merged.length}`,
        name: entry.name,
        label: entry.label,
        count: 1,
        purpose: entry.purpose,
        outcome: entry.outcome,
      });
    }
  }

  const limit = Math.max(1, maxVisible);
  let visible = merged;
  let overflowCount = 0;
  let overflowNames: string[] = [];
  if (merged.length > limit) {
    const headCount = Math.max(1, limit - 1);
    const folded = merged.slice(headCount, -1);
    visible = [...merged.slice(0, headCount), merged[merged.length - 1]];
    overflowCount = folded.length;
    overflowNames = folded.map((item) =>
      item.count > 1 ? `${item.label} ×${item.count}` : item.label,
    );
  }

  const formatChip = (item: InlineToolTrailItem) =>
    item.count > 1 ? `${item.label} ×${item.count}` : item.label;
  const headlineParts = visible.map(formatChip);
  if (overflowCount > 0) {
    headlineParts.splice(headlineParts.length - 1, 0, `+${overflowCount} 项`);
  }

  return {
    items: merged,
    visible,
    overflowCount,
    overflowNames,
    headline: headlineParts.join(" · "),
  };
}

/** 回答流内的极短动作摘要：流中跟随最新活动工具，结束后呈现可读工具轨迹与受控依据 */
export function deriveInlineSummary(input: {
  run?: ResearchRun;
  detail?: RunDetail;
  steps: readonly TimelineStep[];
  calls?: readonly PublicToolCall[];
  live: boolean;
  stopped: boolean;
  stopping?: boolean;
  reconnecting?: boolean;
  needsVerify?: boolean;
  durationMs: number | null;
  refCount?: number;
}): InlineRunSummary {
  const {
    run,
    detail,
    steps,
    calls = [],
    live,
    stopped,
    stopping = false,
    reconnecting = false,
    needsVerify = false,
    durationMs,
    refCount = 0,
  } = input;
  const current = detail ?? run;
  const stale = !live && current?.status === "running";
  const activeRun = current ? current.status === "running" && !stale : live;
  const toolTrail = summarizeInlineToolTrail({ steps, calls });

  // 收集受控位置/证据徽标（优先来自工具公开位置，次选 trace 核验计数或外部引用数）
  const allLocations: ToolLocation[] = [];
  const allEvidenceIds: string[] = [];
  for (const call of calls) {
    for (const id of call.evidenceIds) allEvidenceIds.push(id);
    for (const loc of call.locations) allLocations.push(loc);
  }
  let evidenceBadges = formatLocationBadges(allLocations, allEvidenceIds, 3);
  if (evidenceBadges.length === 0) {
    const verificationStep = [...steps].reverse().find((step) => step.kind === "verification");
    const retainedMatch = verificationStep?.citationSummary?.match(/保留\s+(\d+)/);
    const retainedCount = retainedMatch ? Number(retainedMatch[1]) : 0;
    if (retainedCount > 0) {
      evidenceBadges = [`${retainedCount} 处核验依据`];
    } else if (refCount > 0) {
      evidenceBadges = [`${refCount} 处依据`];
    }
  }

  const waitingCall = calls.find((call) => call.status === "approval");
  const waitingStep = steps.find((step) => step.kind === "approval" && step.status === "running");
  const runningCall = [...calls]
    .reverse()
    .find((call) => call.status === "running" || call.status === "approved_pending");
  const runningStep = [...steps].reverse().find((step) => step.status === "running");

  if (stopping || (stale && stopped) || current?.reason === "stop_unconfirmed") {
    return {
      tone: "stopping",
      statusLabel: "停止中",
      headline: "正在等待服务端确认停止",
      toolTrail,
      evidenceBadges,
      durationMs,
      stepCount: steps.length,
      readOnly: !live,
    };
  }

  if (needsVerify) {
    return {
      tone: "danger",
      statusLabel: "待核对",
      headline: "续接边界已失效，请核对历史与进度",
      toolTrail,
      evidenceBadges,
      durationMs,
      stepCount: steps.length,
      readOnly: true,
    };
  }

  if (reconnecting && activeRun) {
    return {
      tone: "warning",
      statusLabel: "重连中",
      headline: "连接断开，正在重连补齐输出…",
      toolTrail,
      evidenceBadges,
      durationMs,
      stepCount: steps.length,
      readOnly: false,
    };
  }

  if (activeRun) {
    if (waitingCall || waitingStep) {
      return {
        tone: "waiting",
        statusLabel: "等待确认",
        headline: waitingCall
          ? `等待确认 · ${waitingCall.label}`
          : (waitingStep?.label ?? "等待人工确认"),
        toolTrail,
        evidenceBadges,
        durationMs,
        stepCount: steps.length,
        readOnly: false,
      };
    }
    if (runningCall) {
      return {
        tone: "running",
        statusLabel: runningCall.status === "approved_pending" ? "已批准" : "进行中",
        headline:
          runningCall.status === "approved_pending"
            ? `${runningCall.label} · 等待执行结果`
            : cleanActionHeadline(runningCall.summary, runningCall.label),
        toolTrail,
        evidenceBadges,
        durationMs,
        stepCount: steps.length,
        readOnly: false,
      };
    }
    if (runningStep) {
      return {
        tone: "running",
        statusLabel: "进行中",
        headline: cleanActionHeadline(runningStep.summary, runningStep.label),
        toolTrail,
        evidenceBadges,
        durationMs,
        stepCount: steps.length,
        readOnly: false,
      };
    }
    return {
      tone: "running",
      statusLabel: "进行中",
      headline: modeTitle(current?.mode),
      toolTrail,
      evidenceBadges,
      durationMs,
      stepCount: steps.length,
      readOnly: false,
    };
  }

  const rawStatus: RunStatus =
    current?.status ??
    (stopped
      ? "cancelled"
      : steps.some((step) => step.status === "failed")
        ? "failed"
        : "completed");
  const reason = current?.reason ?? null;

  if (stale && rawStatus === "running") {
    return {
      tone: "danger",
      statusLabel: "连接中断",
      headline:
        steps.length > 0 ? `保留 ${steps.length} 步记录，终态未确认` : "连接中断，终态未确认",
      toolTrail,
      evidenceBadges,
      durationMs,
      stepCount: steps.length,
      readOnly: true,
    };
  }

  const failedStep = [...steps].reverse().find((step) => step.status === "failed");
  const stoppedStep = [...steps]
    .reverse()
    .find(
      (step) =>
        step.status === "cancelled" ||
        step.status === "interrupted" ||
        step.status === "disconnected" ||
        step.status === "paused",
    );
  const completedTools = steps.filter(
    (step) => step.kind === "tool" && step.status === "completed",
  );
  const lastTool = completedTools.at(-1);

  if (rawStatus === "failed") {
    const why = (reason && FAILURE_LABELS[reason]) ?? failedStep?.reasonLabel;
    return {
      tone: "danger",
      statusLabel: "失败",
      headline: failedStep
        ? `${failedStep.label}失败${why ? ` · ${why}` : ""}`
        : why || `${modeTitle(current?.mode)}未完成`,
      toolTrail,
      evidenceBadges,
      durationMs,
      stepCount: steps.length,
      readOnly: true,
    };
  }

  if (rawStatus === "interrupted" && reason === "timeout") {
    return {
      tone: "danger",
      statusLabel: "已超时",
      headline: stoppedStep ? `超时停在 ${stoppedStep.label}` : "运行超时，已保留已完成步骤",
      toolTrail,
      evidenceBadges,
      durationMs,
      stepCount: steps.length,
      readOnly: true,
    };
  }

  if (rawStatus === "interrupted" || rawStatus === "disconnected") {
    const why = reason && FAILURE_LABELS[reason];
    return {
      tone: "danger",
      statusLabel: rawStatus === "disconnected" ? "连接中断" : "意外中断",
      headline: why || (stoppedStep ? `中断于 ${stoppedStep.label}` : "运行中断，已保留阶段快照"),
      toolTrail,
      evidenceBadges,
      durationMs,
      stepCount: steps.length,
      readOnly: true,
    };
  }

  if (rawStatus === "cancelled") {
    return {
      tone: "neutral",
      statusLabel: "已停止",
      headline: toolTrail.headline
        ? `已停止 · ${toolTrail.headline}`
        : steps.length > 0
          ? `已停止 · 保留 ${steps.length} 步记录`
          : "已停止，未生成完整步骤",
      toolTrail,
      evidenceBadges,
      durationMs,
      stepCount: steps.length,
      readOnly: true,
    };
  }

  if (rawStatus === "paused") {
    if (reason === "cancelled") {
      return {
        tone: "neutral",
        statusLabel: "已停止",
        headline: "已停止，进度已保存",
        toolTrail,
        evidenceBadges,
        durationMs,
        stepCount: steps.length,
        readOnly: true,
      };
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
      toolTrail,
      evidenceBadges,
      durationMs,
      stepCount: steps.length,
      readOnly: true,
    };
  }

  if (rawStatus === "rejected") {
    return {
      tone: "warning",
      statusLabel: "已拒绝",
      headline: "人工已拒绝执行，原件未修改",
      toolTrail,
      evidenceBadges,
      durationMs,
      stepCount: steps.length,
      readOnly: true,
    };
  }

  // completed
  const headline =
    toolTrail.headline ||
    (steps.length > 0
      ? completedTools.length === 1 && lastTool?.summary
        ? cleanActionHeadline(lastTool.summary, lastTool.label)
        : `共 ${steps.length} 步`
      : modeTitle(current?.mode));

  return {
    tone: "success",
    statusLabel: "已完成",
    headline,
    toolTrail,
    evidenceBadges,
    durationMs,
    stepCount: steps.length,
    readOnly: true,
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
