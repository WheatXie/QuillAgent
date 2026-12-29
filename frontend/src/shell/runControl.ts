/**
 * #23 运行中纠偏、可靠 SSE 续流与真实停止的纯协议与状态机模块。
 * 约束：
 * - 零运行时相对导入（仅 import type），可直接在 Node 测试中导入验证
 * - 绝不使用 localStorage / sessionStorage / URL 持久化消息、图文、游标或审批
 * - 严格按 (sessionId, runId) 隔离，Timeline 摘要绝不携带用户纠偏原文或 client_id
 */
import type {
  ApiFailure,
  ChatMode,
  ResearchRun,
  RunNode,
  RunStatus,
  SteeringEvent,
  SteeringHistoryItem,
  SteeringReceipt,
  SteeringStatus,
  StreamEvent,
  StreamInvalidEvent,
  StreamTurnInput,
} from "@/api";

/* ------------------------------------------------------------- constants */

export const STEERING_CLIENT_ID_PATTERN = /^[a-zA-Z0-9._-]{1,64}$/;
export const STEERING_MAX_CHARS = 2000;
export const STEERING_MAX_ITEMS = 16;
export const RUN_ID_PATTERN = /^[a-f0-9]{12}$/;
export const EVENT_ID_PATTERN = /^([a-f0-9]{12}):([1-9][0-9]{0,11})$/;

export const DEFAULT_RECONNECT_DELAYS_MS = [500, 1000, 2000, 4000, 8000] as const;

/* ----------------------------------------------------------- SSE parser */

export interface SseFrame {
  id: string | null;
  event: string;
  data: string;
}

export interface SseParser {
  /** 推入一块字节或字符串，仅返回由空行完整结束的帧；半帧留在缓冲区 */
  push: (chunk: Uint8Array | string) => SseFrame[];
  /** 流结束时调用：丢弃未闭合的残留半帧，绝不伪造完整事件 */
  finish: () => void;
  /** 当前缓冲区中是否残留未闭合半帧 */
  hasTrailingPartial: () => boolean;
}

/**
 * 符合 WHATWG SSE 规范的流式增量解析器：
 * - 容错任意拆包（包括多字节 UTF-8 跨块拆分）、CRLF / LF / CR 换行、多行 data:
 * - 忽略以冒号开头的心跳注释（如 : ping）
 * - 遇到未以空行闭合的残留半帧时丢弃，绝不前进游标
 */
export function createSseParser(): SseParser {
  const decoder = new TextDecoder("utf-8");
  let pendingText = "";
  let pendingCR = false;

  let frameEvent = "";
  let frameId: string | null = null;
  let frameData: string[] = [];
  let hasFields = false;

  function resetFrame() {
    frameEvent = "";
    frameId = null;
    frameData = [];
    hasFields = false;
  }

  function flushFrame(out: SseFrame[]) {
    if (!hasFields && frameData.length === 0) {
      resetFrame();
      return;
    }
    if (frameData.length > 0) {
      out.push({
        id: frameId,
        event: frameEvent || "message",
        data: frameData.join("\n"),
      });
    }
    resetFrame();
  }

  function processLine(line: string, out: SseFrame[]) {
    if (line === "") {
      flushFrame(out);
      return;
    }
    // 注释行（如 : ping）不影响当前帧也不推进游标
    if (line.startsWith(":")) {
      return;
    }
    const colon = line.indexOf(":");
    const field = colon === -1 ? line : line.slice(0, colon);
    let value = colon === -1 ? "" : line.slice(colon + 1);
    if (value.startsWith(" ")) value = value.slice(1);

    if (field === "data") {
      frameData.push(value);
      hasFields = true;
    } else if (field === "event") {
      frameEvent = value;
      hasFields = true;
    } else if (field === "id") {
      if (!value.includes("\0")) {
        frameId = value;
        hasFields = true;
      }
    }
    // retry 及未知字段安全忽略
  }

  function push(chunk: Uint8Array | string): SseFrame[] {
    const out: SseFrame[] = [];
    let text = typeof chunk === "string" ? chunk : decoder.decode(chunk, { stream: true });
    if (!text) return out;

    // 剥除跨包拆开的 \r + \n 中的尾部 \n
    if (pendingCR) {
      pendingCR = false;
      if (text.startsWith("\n")) {
        text = text.slice(1);
      }
    }

    // 处理 UTF-8 BOM（仅首包开头）
    if (pendingText === "" && !hasFields && frameData.length === 0 && text.startsWith("\ufeff")) {
      text = text.slice(1);
    }

    pendingText += text;
    let start = 0;
    for (let i = 0; i < pendingText.length; i += 1) {
      const ch = pendingText[i];
      if (ch === "\n") {
        processLine(pendingText.slice(start, i), out);
        start = i + 1;
      } else if (ch === "\r") {
        processLine(pendingText.slice(start, i), out);
        if (i + 1 < pendingText.length) {
          if (pendingText[i + 1] === "\n") {
            i += 1;
          }
          start = i + 1;
        } else {
          pendingCR = true;
          start = i + 1;
        }
      }
    }
    pendingText = pendingText.slice(start);
    return out;
  }

  function finish() {
    // 冲刷解码器内部残留字节，但不闭合任何未以空行结束的半帧，直接丢弃
    try {
      decoder.decode();
    } catch {
      // 忽略截断 UTF-8 解码异常
    }
    pendingText = "";
    pendingCR = false;
    resetFrame();
  }

  function hasTrailingPartial(): boolean {
    return pendingText.length > 0 || frameData.length > 0 || hasFields;
  }

  return { push, finish, hasTrailingPartial };
}

export function parseEventCursor(
  id: string | null,
  expectedRunId: string,
): { runId: string; seq: number } | null {
  if (!id) return null;
  const match = EVENT_ID_PATTERN.exec(id);
  if (!match) return null;
  const runId = match[1];
  if (runId !== expectedRunId) return null;
  const seq = Number(match[2]);
  if (!Number.isSafeInteger(seq) || seq < 1) return null;
  return { runId, seq };
}

/* -------------------------------------------------- root trace & cancel */

export type RootTerminalKind =
  | "running"
  | "completed_awaiting_done"
  | "stopped_saved"
  | "stopped"
  | "paused_other"
  | "failed"
  | "interrupted";

/**
 * 严格区分根运行节点（node.kind === "run"）与子步骤（如 model 被取消但 run 仍在运行）：
 * - 只有 node.kind === "run" 且 run_id 匹配时才判定整轮状态
 * - paused + reason === "cancelled" 表示确认停止并保留断点（"已停止，进度已保存"）
 * - paused + 其他 reason（如 timeout / disconnected）绝不误判为取消
 * - completed 仍需等待后续 done 事件落真实助手文本
 */
export function classifyRootTrace(
  run: ResearchRun,
  node: RunNode,
  expectedRunId?: string | null,
): RootTerminalKind | null {
  if (expectedRunId && run.run_id !== expectedRunId) return null;
  if (node.kind !== "run") return null;
  if (run.status === "running") return "running";
  if (run.status === "completed") return "completed_awaiting_done";
  if (run.status === "paused") {
    return run.reason === "cancelled" ? "stopped_saved" : "paused_other";
  }
  if (run.status === "cancelled") return "stopped";
  if (run.status === "failed" || run.status === "rejected") return "failed";
  return "interrupted";
}

export function isConfirmedStopStatus(status: RunStatus, reason: string | null): boolean {
  return status === "cancelled" || (status === "paused" && reason === "cancelled");
}

export function describeStreamInvalidReason(reason: string, status?: string): string {
  switch (reason) {
    case "restart":
      return "服务已重启，无法继续实时接收，请核对已保存的历史与研究进度。";
    case "approval_expired":
      return "待确认的审批已失效或原件已变化，未自动执行，请核对最新状态。";
    case "overwritten":
    case "expired":
    case "invalid_cursor":
      return "续接游标已失效，已停止自动重连，请核对历史与研究进度。";
    case "too_many_readers":
      return "当前订阅连接过多，已停止自动重连，请稍后核对进度。";
    case "reconnect_exhausted":
      return "多次重连仍未恢复，已停止自动重试，请手动核对历史与研究进度。";
    case "http_error":
      return "续接请求被服务端拒绝，已停止自动重连，请核对历史与研究进度。";
    default:
      if (status === "completed") {
        return "该轮可能已在服务端完成，请核对会话历史。";
      }
      return "续接边界已失效，已停止自动重连，请核对历史与研究进度。";
  }
}

export type CancelRequestOutcome =
  | { kind: "accepted" }
  | { kind: "settling"; message: string }
  | { kind: "already_ended"; message: string }
  | { kind: "failed"; retryable: boolean; message: string };

/** 解析 POST /runs/{run_id}/cancel 响应或错误；绝不把 200 OK 误判为终态已停止 */
export function resolveCancelOutcome(
  result: { ok: true } | { ok: false; error: unknown },
): CancelRequestOutcome {
  if (result.ok) {
    return { kind: "accepted" };
  }
  const err = result.error as Partial<ApiFailure> & {
    status?: number;
    code?: number;
    message?: string;
  };
  const status = typeof err?.status === "number" ? err.status : 0;
  const code = typeof err?.code === "number" ? err.code : null;
  // 409 RUN_SETTLING：后端已进入最后一次落库提交，无法再取消，等待 done 即可
  if (status === 409 || code === 40921) {
    return {
      kind: "settling",
      message: err.message || "本轮正在保存最终结果，即将完成。",
    };
  }
  // 404 RUN_MISSING：运行已结束或不在活跃表中，需向服务端核对真实终态
  if (status === 404 || code === 40410) {
    return {
      kind: "already_ended",
      message: err.message || "该轮已结束，正在核对最终状态。",
    };
  }
  return {
    kind: "failed",
    retryable: true,
    message:
      typeof err?.message === "string" && err.message.trim()
        ? err.message
        : "停止请求未送达，可重试停止。",
  };
}

/* -------------------------------------------------- resumable stream IO */

export type ResumableStreamEvent =
  | StreamEvent
  | { type: "run_started"; run_id: string; session_id: string; resumable: boolean }
  | { type: "stream_disconnected"; run_id: string; attempt: number; maxAttempts: number }
  | { type: "stream_reconnected"; run_id: string }
  | {
      type: "approval_reverified";
      approval_id: string;
      call_id: string;
      tool: string;
      arguments: Record<string, unknown>;
      reason: string;
      preview?: unknown;
    }
  | {
      type: "run_stopped";
      run_id: string;
      status: "cancelled" | "paused";
      reason: string | null;
      savedCheckpoint: boolean;
    }
  | {
      type: "run_ended";
      run_id: string;
      status: RunStatus;
      reason: string | null;
    };

export interface ResumableStreamOptions {
  signal?: AbortSignal;
  fetchImpl?: typeof fetch;
  reconnectDelaysMs?: readonly number[];
  sleepImpl?: (ms: number, signal?: AbortSignal) => Promise<void>;
}

function defaultSleep(ms: number, signal?: AbortSignal): Promise<void> {
  return new Promise((resolve) => {
    if (signal?.aborted || ms <= 0) {
      resolve();
      return;
    }
    const timer = setTimeout(() => {
      signal?.removeEventListener("abort", onAbort);
      resolve();
    }, ms);
    function onAbort() {
      clearTimeout(timer);
      resolve();
    }
    signal?.addEventListener("abort", onAbort, { once: true });
  });
}

async function readFailureMessage(response: Response): Promise<{
  message: string;
  code: number | null;
  status: number;
}> {
  const text = await response.text().catch(() => "");
  let message = text;
  let code: number | null = null;
  try {
    const parsed: unknown = JSON.parse(text);
    if (parsed && typeof parsed === "object") {
      const rec = parsed as Record<string, unknown>;
      if (typeof rec.message === "string") message = rec.message;
      if (typeof rec.code === "number") code = rec.code;
    }
  } catch {
    // 非 JSON 保持原文
  }
  return {
    message: message || `请求失败（${response.status}）`,
    code,
    status: response.status,
  };
}

function isNonRetryableHttpStatus(status: number): boolean {
  // 4xx 除 408 / 429 外一律不可重试（如 400/401/403/404/409/410/422）
  return status >= 400 && status < 500 && status !== 408 && status !== 429;
}

export function buildTurnRequestPayload(input: StreamTurnInput): Record<string, unknown> {
  const payloadBody: Record<string, unknown> = { content: input.content };
  if (input.effort) payloadBody.effort = input.effort;
  if (input.resume_id) payloadBody.resume_id = input.resume_id;
  if (input.show_reasoning !== undefined) payloadBody.show_reasoning = input.show_reasoning;
  if (input.model) payloadBody.model = input.model;
  if (input.file_id) payloadBody.file_id = input.file_id;
  if (input.scope) payloadBody.scope = input.scope;
  if (input.mode) payloadBody.mode = input.mode;
  if (input.team && input.mode === "agent" && !input.resume_id) payloadBody.team = true;
  if (input.active_file_id) payloadBody.active_file_id = input.active_file_id;
  if (input.active_file_id && input.reading_context && input.mode !== "rag") {
    const rc = input.reading_context;
    const sanitizedContext: Record<string, unknown> = {
      ...(rc.source_hash ? { source_hash: rc.source_hash } : {}),
      ...(rc.notes_version !== undefined ? { notes_version: rc.notes_version } : {}),
      ...(rc.page !== undefined ? { page: rc.page } : {}),
      ...(rc.selection ? { selection: rc.selection } : {}),
      ...(rc.selected_ids?.length ? { selected_ids: rc.selected_ids } : {}),
      ...(!input.resume_id && rc.visual?.allow_once ? { visual: rc.visual } : {}),
    };
    if (Object.keys(sanitizedContext).length > 0) {
      payloadBody.reading_context = sanitizedContext;
    }
  }
  return payloadBody;
}

export function buildStreamTurnUrl(
  sessionId: string,
  options: { trace?: boolean; resumable?: boolean; activity?: boolean },
): string {
  const base = `/api/sessions/${encodeURIComponent(sessionId)}/turns/stream`;
  const params = new URLSearchParams();
  if (options.resumable) params.set("resumable", "true");
  if (options.trace) params.set("trace", "true");
  if (options.activity) params.set("activity", "true");
  const qs = params.toString();
  return qs ? `${base}?${qs}` : base;
}

export function buildResumeEventsUrl(
  sessionId: string,
  runId: string,
  cursor: string | null,
): string {
  const base = `/api/sessions/${encodeURIComponent(sessionId)}/runs/${encodeURIComponent(runId)}/events`;
  if (!cursor) return base;
  return `${base}?cursor=${encodeURIComponent(cursor)}`;
}

/**
 * 可靠续流驱动器：
 * - POST 仅发一次（绝不自动再次 POST 创建新任务）
 * - 同一轮同一时刻仅维持一条活跃订阅
 * - 只推进完整帧游标；断线时丢弃半帧，立即可通知冻结未决审批
 * - 未决审批断线恢复时退回到该审批之前的上一个完整游标，经 GET 由服务端重新校验，重送同 id 只更新解冻同卡
 * - 遇 stream_invalid、不可重试 4xx 或达到重连上限立即停止，给出待核对边界
 * - 正确处理 root trace 的 paused+cancelled（已停止，进度已保存）、cancelled（已停止）、completed（等 done）
 */
export async function* runResumableTurn(
  sessionId: string,
  input: StreamTurnInput,
  options: ResumableStreamOptions = {},
): AsyncGenerator<ResumableStreamEvent> {
  const fetchFn = options.fetchImpl ?? globalThis.fetch;
  const delays = options.reconnectDelaysMs ?? DEFAULT_RECONNECT_DELAYS_MS;
  const sleepFn = options.sleepImpl ?? defaultSleep;
  const signal = options.signal;

  const wantResumable = Boolean(input.resumable);
  const url = buildStreamTurnUrl(sessionId, {
    trace: Boolean(input.trace || wantResumable),
    resumable: wantResumable,
    activity: Boolean(input.activity),
  });
  const payloadBody = buildTurnRequestPayload(input);

  const initialResponse = await fetchFn(url, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(payloadBody),
    signal,
  });
  if (!initialResponse.ok) {
    const fail = await readFailureMessage(initialResponse);
    const error = new Error(fail.message) as Error & { code: number | null; status: number };
    error.code = fail.code;
    error.status = fail.status;
    throw error;
  }
  if (!initialResponse.body) {
    throw new Error("这一轮没有返回内容");
  }

  const headerRunId = initialResponse.headers?.get?.("x-run-id")?.trim() ?? "";
  const validRunId = RUN_ID_PATTERN.test(headerRunId) ? headerRunId : null;
  const resumableActive = wantResumable && validRunId !== null;

  if (validRunId) {
    yield {
      type: "run_started",
      run_id: validRunId,
      session_id: sessionId,
      resumable: resumableActive,
    };
  }

  let runId: string | null = validRunId;
  let lastCompleteCursor: string | null = null;
  let highestProcessedSeq = 0;
  let completedWithDone = false;
  let endedWithError = false;
  let invalidBoundary = false;
  let rootTerminal: RootTerminalKind | null = null;
  let rootStatus: RunStatus = "running";
  let rootReason: string | null = null;

  // 记录每个尚未解决的 approval_required 在它之前收到的上一个完整游标，断线重连时据此回退核验
  const pendingApprovalPrevCursor = new Map<string, string | null>();
  const frozenApprovals = new Set<string>();
  const resolvedApprovals = new Set<string>();

  let currentResponse: Response | null = initialResponse;
  let attempts = 0;

  async function* consumeResponse(response: Response): AsyncGenerator<ResumableStreamEvent> {
    if (!response.body) throw new Error("连接没有返回事件流");
    const reader = response.body.getReader();
    const parser = createSseParser();
    try {
      for (;;) {
        if (signal?.aborted) return;
        const { value, done } = await reader.read();
        if (done) break;
        const frames = parser.push(value);
        for (const frame of frames) {
          if (signal?.aborted) return;
          let parsed: unknown;
          try {
            parsed = JSON.parse(frame.data);
          } catch {
            continue;
          }
          if (!parsed || typeof parsed !== "object") continue;
          const event = parsed as StreamEvent;

          // 失效边界事件（无 id）：立即终止，不推进游标，不自动重试；绝不回显不可信上游原文
          if (frame.event === "stream_invalid" || event.type === "stream_invalid") {
            const inv = event as Partial<StreamInvalidEvent>;
            const invRunId = typeof inv.run_id === "string" ? inv.run_id : "";
            if (runId && invRunId && invRunId !== runId) continue;
            invalidBoundary = true;
            const reason =
              typeof inv.reason === "string" && inv.reason.trim() ? inv.reason.trim() : "unknown";
            const status =
              typeof inv.status === "string" && inv.status.trim() ? inv.status.trim() : "unknown";
            const node = typeof inv.node === "string" ? inv.node : null;
            yield {
              type: "stream_invalid",
              run_id: invRunId || runId || "",
              reason,
              status,
              node,
              message: describeStreamInvalidReason(reason, status),
            };
            return;
          }

          // 校验 run_id 一致性，防止串轮
          if (event.type === "trace") {
            if (event.run.session_id && event.run.session_id !== sessionId) continue;
            if (runId && event.run.run_id !== runId) continue;
            if (!runId && RUN_ID_PATTERN.test(event.run.run_id)) {
              runId = event.run.run_id;
            }
          } else if (event.type === "steering") {
            if (runId && event.run_id !== runId) continue;
          }

          const cursorInfo = runId ? parseEventCursor(frame.id, runId) : null;
          if (frame.id && runId && !cursorInfo) {
            // 非本轮或非法游标帧不推进游标
            continue;
          }

          const isDuplicate = cursorInfo !== null && cursorInfo.seq <= highestProcessedSeq;
          if (isDuplicate) {
            // 仅在断线回退核验未决审批时，服务端重送同 approval_id 用于更新并解冻同卡
            if (
              event.type === "approval_required" &&
              frozenApprovals.has(event.approval_id) &&
              !resolvedApprovals.has(event.approval_id)
            ) {
              frozenApprovals.delete(event.approval_id);
              yield {
                type: "approval_reverified",
                approval_id: event.approval_id,
                call_id: event.call_id,
                tool: event.tool,
                arguments: event.arguments,
                reason: event.reason,
                preview: event.preview,
              };
            }
            continue;
          }

          // 在推进游标前，先为新的 approval_required 记下它之前的上一个完整游标
          const prevCursorBeforeFrame = lastCompleteCursor;

          if (event.type === "approval_required") {
            if (resolvedApprovals.has(event.approval_id)) {
              if (cursorInfo !== null) {
                highestProcessedSeq = cursorInfo.seq;
                lastCompleteCursor = frame.id;
                attempts = 0;
              }
              continue;
            }
            if (!pendingApprovalPrevCursor.has(event.approval_id)) {
              pendingApprovalPrevCursor.set(event.approval_id, prevCursorBeforeFrame);
            }
            frozenApprovals.delete(event.approval_id);
          } else if (event.type === "approval_resolved") {
            resolvedApprovals.add(event.approval_id);
            pendingApprovalPrevCursor.delete(event.approval_id);
            frozenApprovals.delete(event.approval_id);
          } else if (event.type === "trace") {
            const rootKind = classifyRootTrace(event.run, event.node, runId);
            if (rootKind !== null) {
              rootTerminal = rootKind;
              rootStatus = event.run.status;
              rootReason = event.run.reason;
            }
          } else if (event.type === "done") {
            completedWithDone = true;
            pendingApprovalPrevCursor.clear();
            frozenApprovals.clear();
          } else if (event.type === "error") {
            endedWithError = true;
            pendingApprovalPrevCursor.clear();
            frozenApprovals.clear();
          }

          yield event;

          // 完整处理后才移动游标（跳号允许，单调递增）
          if (cursorInfo !== null) {
            highestProcessedSeq = cursorInfo.seq;
            lastCompleteCursor = frame.id;
            attempts = 0;
          }

          if (completedWithDone || endedWithError) {
            return;
          }
        }
      }
    } finally {
      parser.finish();
      try {
        await reader.cancel();
      } catch {
        // 忽略关闭读流异常
      }
      try {
        reader.releaseLock();
      } catch {
        // 忽略释放锁异常
      }
    }
  }

  for (;;) {
    let streamError = false;
    let consumedStream = false;
    try {
      if (currentResponse) {
        consumedStream = true;
        yield* consumeResponse(currentResponse);
      }
    } catch (error) {
      if (signal?.aborted) return;
      if (!resumableActive) throw error;
      streamError = true;
    } finally {
      currentResponse = null;
    }

    if (signal?.aborted || completedWithDone || endedWithError || invalidBoundary) {
      return;
    }

    // 正常 EOF 且服务端已发出明确的停止/终止根节点 trace：完成收尾，绝不等永远不会发的 done
    if (consumedStream && !streamError) {
      if (rootTerminal === "stopped_saved" || rootTerminal === "stopped") {
        yield {
          type: "run_stopped",
          run_id: runId ?? "",
          status: rootTerminal === "stopped_saved" ? "paused" : "cancelled",
          reason: rootReason,
          savedCheckpoint: rootTerminal === "stopped_saved",
        };
        return;
      }
      if (
        rootTerminal === "paused_other" ||
        rootTerminal === "failed" ||
        rootTerminal === "interrupted"
      ) {
        yield {
          type: "run_ended",
          run_id: runId ?? "",
          status: rootStatus,
          reason: rootReason,
        };
        return;
      }
    }

    // 非续接流意外断线直接结束，由外层提示未收到保存回执
    if (!resumableActive || !runId) {
      return;
    }

    // 断线立即冻结所有未决审批（即使尚未收到终态）
    for (const approvalId of pendingApprovalPrevCursor.keys()) {
      frozenApprovals.add(approvalId);
    }

    if (attempts >= delays.length) {
      yield {
        type: "stream_invalid",
        run_id: runId,
        reason: "reconnect_exhausted",
        status: rootStatus,
        node: null,
        message: describeStreamInvalidReason("reconnect_exhausted", rootStatus),
      };
      return;
    }

    attempts += 1;
    yield {
      type: "stream_disconnected",
      run_id: runId,
      attempt: attempts,
      maxAttempts: delays.length,
    };

    const waitMs = delays[attempts - 1] ?? delays[delays.length - 1] ?? 1000;
    await sleepFn(waitMs, signal);
    if (signal?.aborted) return;

    // 计算续接游标：若存在未决审批，退回该审批之前的上一个完整游标，让服务端重新校验批准状态
    let reconnectCursor: string | null = lastCompleteCursor;
    if (pendingApprovalPrevCursor.size > 0) {
      const firstPrev = pendingApprovalPrevCursor.values().next().value;
      reconnectCursor = firstPrev ?? null;
    }

    const resumeUrl = buildResumeEventsUrl(sessionId, runId, reconnectCursor);
    const headers: Record<string, string> = {};
    if (reconnectCursor) {
      headers["Last-Event-ID"] = reconnectCursor;
    }

    let nextResponse: Response;
    try {
      nextResponse = await fetchFn(resumeUrl, {
        method: "GET",
        headers,
        signal,
      });
    } catch {
      if (signal?.aborted) return;
      continue;
    }

    if (!nextResponse.ok) {
      await nextResponse.body?.cancel().catch(() => {});
      if (isNonRetryableHttpStatus(nextResponse.status)) {
        yield {
          type: "stream_invalid",
          run_id: runId,
          reason: "http_error",
          status: rootStatus,
          node: null,
          message: describeStreamInvalidReason("http_error", rootStatus),
        };
        return;
      }
      continue;
    }

    const resumedHeaderRunId = nextResponse.headers?.get?.("x-run-id")?.trim() ?? "";
    if (resumedHeaderRunId && resumedHeaderRunId !== runId) {
      await nextResponse.body?.cancel().catch(() => {});
      yield {
        type: "stream_invalid",
        run_id: runId,
        reason: "invalid_cursor",
        status: "unknown",
        node: null,
        message: describeStreamInvalidReason("invalid_cursor"),
      };
      return;
    }

    if (!nextResponse.body) {
      continue;
    }

    // 建连成功：发出重连成功通知（审批仍保持冻结，直到服务端真正重送同 id 核验通过）
    yield { type: "stream_reconnected", run_id: runId };
    currentResponse = nextResponse;
  }
}

/* ----------------------------------------------------- steering domain */

export type SteeringDeliveryStatus = SteeringStatus | "sending" | "failed";

export interface SteeringEntry {
  key: string;
  clientId?: string;
  sequence?: number;
  content: string;
  status: SteeringDeliveryStatus;
  step: number | null;
  error?: string;
  retryable?: boolean;
}

export interface TimelineSteeringSummary {
  total: number;
  received: number;
  applied: number;
  unapplied: number;
  appliedSteps: number[];
}

let steeringSeq = 0;

/** 生成符合后端校验（1–64 ASCII 字母数字或 _.-）的幂等 client_id */
export function createSteeringClientId(): string {
  steeringSeq = (steeringSeq + 1) % 100000;
  const ts = Date.now().toString(36);
  const rand =
    typeof crypto !== "undefined" && typeof crypto.randomUUID === "function"
      ? crypto.randomUUID().replace(/-/g, "").slice(0, 12)
      : Math.random().toString(36).slice(2, 12);
  return `st_${ts}_${steeringSeq.toString(36)}_${rand}`.slice(0, 64);
}

/** 若内容与上次失联/失败的同一轮投递一致则复用原 client_id，改写内容后必须换新 id */
export function resolveSteeringClientId(input: {
  sessionId: string;
  runId: string;
  content: string;
  previous?: { sessionId: string; runId: string; clientId: string; content: string } | null;
}): string {
  const { sessionId, runId, content, previous } = input;
  if (
    previous &&
    previous.sessionId === sessionId &&
    previous.runId === runId &&
    previous.content === content &&
    STEERING_CLIENT_ID_PATTERN.test(previous.clientId)
  ) {
    return previous.clientId;
  }
  return createSteeringClientId();
}

export interface SteeringGuardInput {
  sessionId: string | null;
  runId: string | null;
  mode: ChatMode | null;
  resumable: boolean;
  connectionState: "live" | "reconnecting" | "invalid";
  cancelState: "idle" | "cancelling" | "confirmed" | "failed" | "settling" | "unconfirmed";
  streamDone: boolean;
  inFlight: boolean;
  content: string;
  hasAttachments: boolean;
  hasSlashTrigger: boolean;
  hasVisualConsent: boolean;
  existingCount: number;
}

export type SteeringGuardResult =
  { ok: true; content: string } | { ok: false; reason: string; message: string };

/**
 * 投递运行中追加指令的前置守卫：
 * - 仅支持的活跃研究 Agent 轮次可投递
 * - 连接未确定、断线、停止中、已终止、边界失效时不乱投，保留文字并如实提示
 * - 绝不把附件、斜杠命令、视觉授权暗中转为纯文本追加
 */
export function validateSteeringSubmit(input: SteeringGuardInput): SteeringGuardResult {
  if (input.inFlight) {
    return { ok: false, reason: "in_flight", message: "上一条追加正在提交，请稍候。" };
  }
  if (input.hasAttachments) {
    return {
      ok: false,
      reason: "attachments",
      message: "运行中追加仅支持纯文本，已保留内容；请移除附件或等本轮结束后发送。",
    };
  }
  if (input.hasSlashTrigger) {
    return {
      ok: false,
      reason: "slash",
      message: "斜杠命令不会作为运行中追加发送，已保留内容；请选择命令或去掉开头斜杠。",
    };
  }
  if (input.hasVisualConsent) {
    return {
      ok: false,
      reason: "visual",
      message: "局部读图授权仅适用于新一轮提问，已保留内容；请关闭读图授权或等本轮结束后发送。",
    };
  }
  if (input.mode && input.mode !== "agent") {
    return {
      ok: false,
      reason: "unsupported_mode",
      message: "当前模式不支持运行中追加，文字已保留，可等本轮结束后发送。",
    };
  }
  if (input.streamDone || input.cancelState === "confirmed") {
    return {
      ok: false,
      reason: "ended",
      message: "本轮已结束，文字已保留，可直接作为下一轮发送。",
    };
  }
  if (input.cancelState === "cancelling" || input.cancelState === "settling") {
    return {
      ok: false,
      reason: "stopping",
      message:
        input.cancelState === "settling"
          ? "本轮正在保存最终结果，暂不能追加，文字已保留。"
          : "正在停止本轮，暂不能追加，文字已保留。",
    };
  }
  if (input.connectionState === "reconnecting") {
    return {
      ok: false,
      reason: "reconnecting",
      message: "连接断开正在重连，暂不能追加，文字已保留。",
    };
  }
  if (input.connectionState === "invalid") {
    return {
      ok: false,
      reason: "invalid",
      message: "连接边界已失效，暂不能追加，文字已保留，请先核对历史。",
    };
  }
  if (!input.resumable || !input.sessionId || !input.runId || !RUN_ID_PATTERN.test(input.runId)) {
    return {
      ok: false,
      reason: "not_ready",
      message: "运行连接尚未就绪，文字已保留，请稍候再发。",
    };
  }
  if (input.existingCount >= STEERING_MAX_ITEMS) {
    return {
      ok: false,
      reason: "limit",
      message: `本轮最多追加 ${STEERING_MAX_ITEMS} 条指令，文字已保留。`,
    };
  }
  const raw = input.content;
  if (!raw.trim()) {
    return { ok: false, reason: "empty", message: "请输入非空的追加内容。" };
  }
  if (raw.includes("\0")) {
    return { ok: false, reason: "invalid_char", message: "追加内容包含非法空字符，请修改后重试。" };
  }
  if (raw.length > STEERING_MAX_CHARS) {
    return {
      ok: false,
      reason: "too_long",
      message: `单条追加不能超过 ${STEERING_MAX_CHARS} 字，当前 ${raw.length} 字，已保留原文。`,
    };
  }
  return { ok: true, content: raw };
}

const STATUS_RANK: Record<SteeringDeliveryStatus, number> = {
  sending: 0,
  failed: 0,
  received: 1,
  unapplied: 2,
  applied: 3,
};

/** 合并服务端状态：单调不回退（applied 绝不回退为 received 或 unapplied） */
export function mergeSteeringStatus(
  current: { status: SteeringDeliveryStatus; step: number | null },
  incoming: { status: SteeringStatus; step: number | null },
): { status: SteeringDeliveryStatus; step: number | null } {
  const curRank = STATUS_RANK[current.status];
  const nextRank = STATUS_RANK[incoming.status];
  if (nextRank > curRank) {
    return {
      status: incoming.status,
      step: incoming.status === "applied" ? (incoming.step ?? current.step) : null,
    };
  }
  if (nextRank === curRank && incoming.status === "applied") {
    return {
      status: "applied",
      step: current.step ?? incoming.step,
    };
  }
  return current;
}

export interface SteeringState {
  entries: SteeringEntry[];
  receiptsBySeq: Record<number, { status: SteeringStatus; step: number | null }>;
}

export const EMPTY_STEERING_STATE: SteeringState = {
  entries: [],
  receiptsBySeq: {},
};

/** 本地开始投递（或复用同 clientId 重试） */
export function beginSteeringSend(
  state: SteeringState,
  clientId: string,
  content: string,
): SteeringState {
  const existingIdx = state.entries.findIndex((item) => item.clientId === clientId);
  if (existingIdx !== -1) {
    const existing = state.entries[existingIdx];
    // 已经拿到服务端确认的条目不再退回 sending
    if (STATUS_RANK[existing.status] >= STATUS_RANK.received) {
      return state;
    }
    const next = [...state.entries];
    next[existingIdx] = {
      ...existing,
      status: "sending",
      error: undefined,
      retryable: undefined,
    };
    return { ...state, entries: next };
  }
  return {
    ...state,
    entries: [
      ...state.entries,
      {
        key: `cid:${clientId}`,
        clientId,
        content,
        status: "sending",
        step: null,
      },
    ],
  };
}

/** 收到 POST /steer 回执：按 clientId 绑定 sequence，并与可能先到的 SSE 回执单调合并 */
export function applySteeringPostReceipt(
  state: SteeringState,
  clientId: string,
  content: string,
  receipt: SteeringReceipt,
): SteeringState {
  const seq = receipt.sequence;
  const cachedSse = state.receiptsBySeq[seq];
  let merged: { status: SteeringDeliveryStatus; step: number | null } = {
    status: receipt.status,
    step: receipt.step,
  };
  if (cachedSse) {
    merged = mergeSteeringStatus(merged, cachedSse);
  }
  const nextReceipts = {
    ...state.receiptsBySeq,
    [seq]: {
      status: merged.status as SteeringStatus,
      step: merged.step,
    },
  };

  const idx = state.entries.findIndex(
    (item) => item.clientId === clientId || item.sequence === seq,
  );
  let entries: SteeringEntry[];
  if (idx !== -1) {
    const existing = state.entries[idx];
    const finalStatus = mergeSteeringStatus(
      { status: existing.status, step: existing.step },
      { status: merged.status as SteeringStatus, step: merged.step },
    );
    entries = [...state.entries];
    entries[idx] = {
      ...existing,
      clientId: existing.clientId ?? clientId,
      sequence: seq,
      content: existing.content || content,
      status: finalStatus.status,
      step: finalStatus.step,
      error: undefined,
      retryable: undefined,
    };
  } else {
    entries = [
      ...state.entries,
      {
        key: `cid:${clientId}`,
        clientId,
        sequence: seq,
        content,
        status: merged.status,
        step: merged.step,
      },
    ];
  }
  entries.sort(
    (a, b) => (a.sequence ?? Number.MAX_SAFE_INTEGER) - (b.sequence ?? Number.MAX_SAFE_INTEGER),
  );
  return { entries, receiptsBySeq: nextReceipts };
}

/** POST /steer 失败：仅在尚未通过 SSE/GET 确认时标为 failed，绝不覆盖已确认状态 */
export function applySteeringPostFailure(
  state: SteeringState,
  clientId: string,
  message: string,
  retryable: boolean,
): SteeringState {
  const idx = state.entries.findIndex((item) => item.clientId === clientId);
  if (idx === -1) return state;
  const existing = state.entries[idx];
  if (STATUS_RANK[existing.status] >= STATUS_RANK.received) {
    return state;
  }
  const next = [...state.entries];
  next[idx] = {
    ...existing,
    status: "failed",
    error: message,
    retryable,
  };
  return { ...state, entries: next };
}

/** 收到 SSE type:'steering'：先登记到 receiptsBySeq（防比 POST 更早到达），并更新已绑定条目 */
export function applySteeringSseEvent(
  state: SteeringState,
  event: SteeringEvent,
  expectedRunId?: string | null,
): SteeringState {
  if (expectedRunId && event.run_id !== expectedRunId) return state;
  const seq = event.sequence;
  const prevCached = state.receiptsBySeq[seq];
  const mergedReceipt = prevCached
    ? mergeSteeringStatus(prevCached, { status: event.status, step: event.step })
    : { status: event.status, step: event.step };
  const nextReceipts = {
    ...state.receiptsBySeq,
    [seq]: {
      status: mergedReceipt.status as SteeringStatus,
      step: mergedReceipt.step,
    },
  };

  const idx = state.entries.findIndex((item) => item.sequence === seq);
  if (idx === -1) {
    return { ...state, receiptsBySeq: nextReceipts };
  }
  const existing = state.entries[idx];
  const merged = mergeSteeringStatus(
    { status: existing.status, step: existing.step },
    { status: event.status, step: event.step },
  );
  if (merged.status === existing.status && merged.step === existing.step) {
    return { ...state, receiptsBySeq: nextReceipts };
  }
  const entries = [...state.entries];
  entries[idx] = {
    ...existing,
    status: merged.status,
    step: merged.step,
    error: undefined,
    retryable: undefined,
  };
  return { entries, receiptsBySeq: nextReceipts };
}

/** 从 GET /runs/{run_id}/steer 对账：补齐断线丢失回执或刷新后的真实持久记录，且不回退已采用状态 */
export function reconcileSteeringHistory(
  state: SteeringState,
  items: readonly SteeringHistoryItem[],
  expectedRunId?: string | null,
): SteeringState {
  let nextReceipts = { ...state.receiptsBySeq };
  const entries = [...state.entries];

  for (const row of items) {
    if (expectedRunId && row.run_id !== expectedRunId) continue;
    const prevCached = nextReceipts[row.sequence];
    const mergedCached = prevCached
      ? mergeSteeringStatus(prevCached, { status: row.status, step: row.step })
      : { status: row.status, step: row.step };
    nextReceipts = {
      ...nextReceipts,
      [row.sequence]: {
        status: mergedCached.status as SteeringStatus,
        step: mergedCached.step,
      },
    };

    const idx = entries.findIndex(
      (item) =>
        (row.client_id && item.clientId === row.client_id) || item.sequence === row.sequence,
    );
    if (idx !== -1) {
      const existing = entries[idx];
      const finalStatus = mergeSteeringStatus(
        { status: existing.status, step: existing.step },
        { status: mergedCached.status as SteeringStatus, step: mergedCached.step },
      );
      entries[idx] = {
        ...existing,
        clientId: existing.clientId ?? row.client_id,
        sequence: row.sequence,
        content: existing.content || row.content,
        status: finalStatus.status,
        step: finalStatus.step,
        error: undefined,
        retryable: undefined,
      };
    } else {
      entries.push({
        key: row.client_id ? `cid:${row.client_id}` : `seq:${row.sequence}`,
        clientId: row.client_id,
        sequence: row.sequence,
        content: row.content,
        status: mergedCached.status,
        step: mergedCached.step,
      });
    }
  }

  entries.sort(
    (a, b) => (a.sequence ?? Number.MAX_SAFE_INTEGER) - (b.sequence ?? Number.MAX_SAFE_INTEGER),
  );
  return { entries, receiptsBySeq: nextReceipts };
}

/**
 * 当运行结束时，将仍停在 received 的条目落为 unapplied（绝不伪造 applied）。
 * 已 applied 的条目原样保留。
 */
export function settleSteeringOnRunEnd(state: SteeringState): SteeringState {
  let changed = false;
  const entries = state.entries.map((entry) => {
    if (entry.status === "received") {
      changed = true;
      return { ...entry, status: "unapplied" as const, step: null };
    }
    return entry;
  });
  return changed ? { ...state, entries } : state;
}

/**
 * 慢响应失败时的草稿保护：
 * - 只有当用户尚未输入新草稿（且仍在同一会话）时才把失败原文自动放回输入框
 * - 若用户已开始写新草稿，绝不覆盖新草稿（失败原文保留在条目中可人工重试/回填/复制）
 */
export function shouldRestoreDraftOnFailure(input: {
  activeSessionId: string;
  originSessionId: string;
  currentDraft: string;
}): boolean {
  return input.activeSessionId === input.originSessionId && input.currentDraft.trim() === "";
}

/** 构造供 Timeline 展示的极简脱敏状态，绝不包含用户纠偏原文或 client_id */
export function summarizeSteeringForTimeline(
  state: SteeringState | undefined,
): TimelineSteeringSummary | undefined {
  if (!state) return undefined;
  let received = 0;
  let applied = 0;
  let unapplied = 0;
  const stepSet = new Set<number>();
  const countedSeqs = new Set<number>();

  for (const entry of state.entries) {
    if (entry.sequence !== undefined) countedSeqs.add(entry.sequence);
    if (entry.status === "received") received += 1;
    else if (entry.status === "applied") {
      applied += 1;
      if (typeof entry.step === "number" && entry.step > 0) stepSet.add(entry.step);
    } else if (entry.status === "unapplied") unapplied += 1;
  }

  for (const [rawSeq, receipt] of Object.entries(state.receiptsBySeq)) {
    const seq = Number(rawSeq);
    if (countedSeqs.has(seq)) continue;
    if (receipt.status === "received") received += 1;
    else if (receipt.status === "applied") {
      applied += 1;
      if (typeof receipt.step === "number" && receipt.step > 0) stepSet.add(receipt.step);
    } else if (receipt.status === "unapplied") unapplied += 1;
  }

  const total = received + applied + unapplied;
  if (total === 0) return undefined;
  return {
    total,
    received,
    applied,
    unapplied,
    appliedSteps: [...stepSet].sort((a, b) => a - b),
  };
}

export function formatTimelineSteeringLabel(summary: TimelineSteeringSummary): string {
  const parts: string[] = [];
  if (summary.applied > 0) {
    const stepText =
      summary.appliedSteps.length > 0 ? `（第 ${summary.appliedSteps.join("、")} 步）` : "";
    parts.push(`已采用 ${summary.applied} 条${stepText}`);
  }
  if (summary.received > 0) {
    parts.push(`已接收 ${summary.received} 条待生效`);
  }
  if (summary.unapplied > 0) {
    parts.push(`结束未采用 ${summary.unapplied} 条`);
  }
  return `运行中追加：${parts.join(" · ")}`;
}

/** 回填未采用/失败的追加内容到当前草稿：已有新草稿时换行追加，绝不静默覆盖 */
export function appendToDraftWithoutOverwrite(currentDraft: string, snippet: string): string {
  const clean = snippet.trim();
  if (!clean) return currentDraft;
  if (!currentDraft.trim()) return clean;
  return `${currentDraft.replace(/\s+$/, "")}\n${clean}`;
}
