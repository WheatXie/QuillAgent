/**
 * #23 运行中纠偏、可靠 SSE 续流与真实停止的纯协议与状态机模块。
 * 约束：
 * - 绝不使用 localStorage / sessionStorage / URL 持久化消息、图文、游标或审批
 * - 严格按 (sessionId, runId) 隔离，Timeline 摘要绝不携带用户纠偏原文或 client_id
 */
import { buildStreamTurnUrl, buildTurnRequestPayload } from "./turnRequest.ts";
export { buildStreamTurnUrl, buildTurnRequestPayload };
import { api, ApiFailure } from "../api.ts";
import type {
  SteeringInstruction,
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
  /** 仅在 POST 或历史确认身份后才绑定服务端 sequence，SSE 本身没有 client_id。 */
  clientSequence?: number;
  sequence?: number;
  missing_sequence?: number;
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

/** 生成符合后端校验（1–64 ASCII 字母数字或 _.-）的幂等 client_id */
export function createSteeringClientId(): string {
  const ts = Date.now().toString(36);
  const rand =
    typeof crypto !== "undefined" && typeof crypto.randomUUID === "function"
      ? crypto.randomUUID().replace(/-/g, "").slice(0, 12)
      : Math.random().toString(36).slice(2, 12);
  return `st_${ts}_${rand}`.slice(0, 64);
}

/** 串行提交只占用首个空位。失联时保留原投递，禁止另一段文字抢占或跳过它。 */
export function prepareSteering(
  state: SteeringState,
  content: string,
  retry?: SteeringEntry,
): SteeringInstruction | null {
  if (state.entries.some((entry) => entry.status === "sending")) return null;
  const pending = state.entries.find((item) => item.status === "failed" && item.retryable);
  if (retry && pending?.key !== retry.key) return null;
  if (pending) {
    if (!pending.clientId || !pending.clientSequence || pending.content !== content) return null;
    return { client_id: pending.clientId, client_sequence: pending.clientSequence, content };
  }
  let sequence = 1;
  while (state.entries.some((entry) => entry.sequence === sequence)) sequence++;
  if (sequence > STEERING_MAX_ITEMS) return null;
  return { client_id: createSteeringClientId(), client_sequence: sequence, content };
}

const conflictMessage = "追加指令的标识或序号冲突，请核对记录后手动回填。";

/** 只在明确拒收或对账结束后放开下一次提交。空历史不能排除原请求稍后才落库。 */
export async function deliverSteering(
  sid: string,
  rid: string,
  form: SteeringInstruction,
  retry = false,
) {
  const { client_id, client_sequence, content } = form;
  let conflict = false;
  try {
    const receipt = await api.steerRun(sid, rid, form, AbortSignal.timeout(10000));
    if (receipt.run_id === rid && receipt.sequence === client_sequence) {
      return { items: [{ ...receipt, client_id, content }] };
    }
  } catch (error) {
    if (error instanceof ApiFailure) {
      const { code, status } = error;
      if (code === 40951) {
        return {
          items: [],
          error: "追加指令缺少前序，本轮已停止，待处理指令未采用。",
          retryable: false,
        };
      }
      conflict = code === 40942;
      // 重发被拒绝不能证明首次请求没有落库。
      if (!retry && !conflict && (isNonRetryableHttpStatus(status) || code === 50341)) {
        return { items: [], error: error.message, retryable: false };
      }
    }
  }
  const items = await api.listSteering(sid, rid, AbortSignal.timeout(5000)).catch(() => []);
  const match = items.find(
    (row) =>
      row.run_id === rid && (row.client_id === client_id || row.sequence === client_sequence),
  );
  if (
    match?.client_id === client_id &&
    match.sequence === client_sequence &&
    match.content === content
  ) {
    return { items };
  }
  if (conflict || match) return { items, error: conflictMessage, retryable: false };
  return {
    items,
    error: "未能确认收件。可按原文重试，或核对记录后回填到下一轮。",
    retryable: true,
  };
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

type ReceiptStatus = Pick<SteeringReceipt, "status" | "step" | "missing_sequence">;

/** 对账晚到时保留已纳入的步号和终态的缺号原因。 */
function mergeSteeringStatus(
  current: ReceiptStatus | undefined,
  incoming: ReceiptStatus,
): ReceiptStatus {
  if (current?.status === "applied") {
    return { status: "applied", step: current.step ?? incoming.step };
  }
  if (incoming.status === "applied") return { status: "applied", step: incoming.step };
  if (current?.status === "unapplied" || incoming.status === "unapplied") {
    return {
      status: "unapplied",
      step: null,
      missing_sequence: incoming.missing_sequence ?? current?.missing_sequence,
    };
  }
  return { status: "received", step: null };
}

export interface SteeringState {
  entries: SteeringEntry[];
  receiptsBySeq: Record<number, ReceiptStatus>;
}

export const EMPTY_STEERING_STATE: SteeringState = {
  entries: [],
  receiptsBySeq: {},
};

/** 本地开始投递（或复用同 clientId 重试） */
export function beginSteeringSend(state: SteeringState, form: SteeringInstruction): SteeringState {
  const { client_id: clientId, client_sequence: clientSequence, content } = form;
  const entry: SteeringEntry = {
    key: `cid:${clientId}`,
    clientId,
    clientSequence,
    content,
    status: "sending",
    step: null,
  };
  const entries = [...state.entries];
  const index = entries.findIndex((item) => item.key === entry.key);
  if (index === -1) entries.push(entry);
  else if (entries[index].retryable) entries[index] = entry;
  return { ...state, entries };
}

/** POST /steer 失败：仅在尚未通过 SSE/GET 确认时标为 failed，绝不覆盖已确认状态 */
export function applySteeringPostFailure(
  state: SteeringState,
  clientId: string,
  message: string,
  retryable: boolean,
): SteeringState {
  const idx = state.entries.findIndex((item) => item.key === `cid:${clientId}`);
  if (idx === -1) return state;
  const existing = state.entries[idx];
  if (existing.sequence !== undefined) {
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
  const status = mergeSteeringStatus(state.receiptsBySeq[seq], event);
  return {
    receiptsBySeq: { ...state.receiptsBySeq, [seq]: status },
    entries: state.entries.map((entry) =>
      entry.sequence === seq ? { ...entry, ...status } : entry,
    ),
  };
}

/** POST 和 GET 共用确认路径。相同编号的其他原文必须独立展示。 */
export function reconcileSteeringHistory(
  state: SteeringState,
  items: readonly SteeringHistoryItem[],
  expectedRunId?: string | null,
): SteeringState {
  const receiptsBySeq = { ...state.receiptsBySeq };
  const entries = [...state.entries];
  for (const row of items) {
    if (expectedRunId && row.run_id !== expectedRunId) continue;
    const confirmed = entries.findIndex((entry) => entry.sequence === row.sequence);
    const previous = entries[confirmed];
    if (previous && (previous.clientId !== row.client_id || previous.content !== row.content)) {
      continue;
    }
    const status = mergeSteeringStatus(receiptsBySeq[row.sequence], row);
    receiptsBySeq[row.sequence] = status;
    if (previous) {
      entries[confirmed] = { ...previous, ...status };
      continue;
    }
    const local = entries.findIndex(
      (entry) =>
        entry.clientId === row.client_id &&
        entry.clientSequence === row.sequence &&
        entry.content === row.content,
    );
    const key = local === -1 ? `seq:${row.sequence}` : entries[local].key;
    const entry: SteeringEntry = {
      key,
      clientId: row.client_id,
      sequence: row.sequence,
      content: row.content,
      ...status,
    };
    if (local !== -1) {
      entries[local] = entry;
      continue;
    }
    // 迟到的历史也可能解开失联期间的冲突。原文留在原条目，不能再用这个序号重试。
    const pending = entries.findIndex(
      (item) =>
        item.retryable && (item.clientSequence === row.sequence || item.clientId === row.client_id),
    );
    if (pending !== -1) {
      entries[pending] = { ...entries[pending], retryable: false, error: conflictMessage };
    }
    entries.push(entry);
  }
  entries.sort(
    (a, b) => (a.sequence ?? Number.MAX_SAFE_INTEGER) - (b.sequence ?? Number.MAX_SAFE_INTEGER),
  );
  return { entries, receiptsBySeq };
}

/**
 * 当运行结束时，将仍停在 received 的条目落为 unapplied（绝不伪造 applied）。
 * 已 applied 的条目原样保留。
 */
export function settleSteeringOnRunEnd(state: SteeringState): SteeringState {
  const receiptsBySeq = { ...state.receiptsBySeq };
  for (const [sequence, receipt] of Object.entries(receiptsBySeq)) {
    if (receipt.status === "received")
      receiptsBySeq[Number(sequence)] = { status: "unapplied", step: null };
  }
  const entries = state.entries.map((entry) =>
    entry.status === "received" ? { ...entry, status: "unapplied" as const, step: null } : entry,
  );
  return { entries, receiptsBySeq };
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
  return input.activeSessionId === input.originSessionId && input.currentDraft === "";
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
  if (!snippet.trim() || currentDraft === snippet) return currentDraft;
  if (!currentDraft || currentDraft.endsWith("\n")) return currentDraft + snippet;
  return `${currentDraft}\n${snippet}`;
}
