import assert from "node:assert/strict";
import test from "node:test";
import { captureLocalSelectionCrop } from "../src/shell/localCropPreview.ts";
import { api } from "../src/api.ts";
import {
  appendActivityEvent,
  completedActivitySummary,
  buildHistoricalToolRecords,
  deriveStopMessage,
  formatCommandDisplay,
  groupActivitySegments,
  sanitizeProgressMessage,
  selectSteeringPrefetchRuns,
  summarizeToolGroup,
  toReadOnlySteeringEntries,
} from "../src/shell/activityStream.ts";
import {
  detectVisualIntentWithoutConsent,
  evaluateVisualConsentGuard,
} from "../src/shell/readingContext.ts";
import {
  buildStreamTurnUrl,
  formatTimelineSteeringLabel,
  runResumableTurn,
  summarizeSteeringForTimeline,
} from "../src/shell/runControl.ts";
import { applyPublicToolEvent, settlePublicToolCalls } from "../src/shell/timelineModel.ts";

const RUN_A = "a1b2c3d4e5f6";
const RUN_B = "f6e5d4c3b2a1";
const APR_ID = "apr_0123456789abcdef0123456789abcdef";

function makeCall(overrides = {}) {
  return {
    id: "call_1",
    name: "search_project",
    label: "检索文献",
    status: "success",
    resultOk: true,
    summary: "已完成：检索文献，共 2 条",
    evidenceIds: ["E1", "E2"],
    locations: [],
    ...overrides,
  };
}

function sseResponse(chunks, { runId = RUN_A, status = 200, errorAfter = false } = {}) {
  const encoder = new TextEncoder();
  let index = 0;
  const stream = new ReadableStream(
    {
      pull(controller) {
        if (index < chunks.length) {
          controller.enqueue(encoder.encode(chunks[index]));
          index += 1;
          return;
        }
        if (errorAfter) controller.error(new TypeError("network drop"));
        else controller.close();
      },
    },
    { highWaterMark: 0 },
  );
  const headers = new Headers({ "content-type": "text/event-stream" });
  if (runId) headers.set("X-Run-ID", runId);
  return new Response(stream, { status, headers });
}

test("#102 命令分组与硬边界拆分：不跨 progress/图像/审批/追加/最终回答合组，同 call_id 原位更新", () => {
  let calls = [];
  let entries = [];

  // 1) list_files + search_project(×2) 紧邻 -> 合为一组
  for (const [id, name] of [
    ["call_1", "list_files"],
    ["call_2", "search_project"],
    ["call_3", "search_project"],
  ]) {
    calls = applyPublicToolEvent(calls, { type: "tool_call", call_id: id, name, arguments: {} });
    entries = appendActivityEvent(entries, { type: "tool_call", call_id: id });
    calls = applyPublicToolEvent(calls, {
      type: "tool_result",
      call_id: id,
      name,
      ok: true,
      summary: "已完成",
    });
    // 同 call_id 的 tool_result 不追加第二条
    entries = appendActivityEvent(entries, { type: "tool_result", call_id: id });
  }

  // 2) progress 作为独立正文段落硬边界（重复同 call_id 自动去重）
  entries = appendActivityEvent(entries, {
    type: "progress",
    call_id: "call_4",
    message: "这次检索返回 2 条候选，接下来核对原文。",
  });
  entries = appendActivityEvent(entries, {
    type: "progress",
    call_id: "call_4",
    message: "重复帧不应出现第二次",
  });

  // 3) read_file 带合法页码
  calls = applyPublicToolEvent(calls, {
    type: "tool_call",
    call_id: "call_4",
    name: "read_file",
    arguments: {},
    page_start: 2,
    page_end: 4,
  });
  entries = appendActivityEvent(entries, { type: "tool_call", call_id: "call_4" });
  calls = applyPublicToolEvent(calls, {
    type: "tool_result",
    call_id: "call_4",
    name: "read_file",
    ok: true,
    summary: "已完成：阅读文献片段，共 1 条（E1）",
  });
  entries = appendActivityEvent(entries, { type: "tool_result", call_id: "call_4" });

  // 4) crop_response 硬边界（至多一次）
  entries = appendActivityEvent(entries, { type: "crop_response" });
  entries = appendActivityEvent(entries, { type: "crop_response" });

  // 5) 用户追加硬边界
  entries = appendActivityEvent(entries, { type: "steering_entry", entryKey: "cid:st_1" });

  // 6) 审批动作（独立于前后工具组）
  calls = applyPublicToolEvent(calls, {
    type: "tool_call",
    call_id: "call_5",
    name: "write_note",
    arguments: {},
  });
  entries = appendActivityEvent(entries, { type: "tool_call", call_id: "call_5" });
  calls = applyPublicToolEvent(calls, {
    type: "approval_required",
    approval_id: APR_ID,
    call_id: "call_5",
    tool: "write_note",
    arguments: { filename: "summary.md", content: "x" },
    reason: "核对笔记",
  });
  entries = appendActivityEvent(entries, {
    type: "approval_required",
    approval_id: APR_ID,
    call_id: "call_5",
  });

  // 7) 审批后又一次检索
  calls = applyPublicToolEvent(calls, {
    type: "tool_call",
    call_id: "call_6",
    name: "search_project",
    arguments: {},
  });
  entries = appendActivityEvent(entries, { type: "tool_call", call_id: "call_6" });
  calls = applyPublicToolEvent(calls, {
    type: "tool_result",
    call_id: "call_6",
    name: "search_project",
    ok: true,
    summary: "已完成",
  });

  // 8) 最终回答
  entries = appendActivityEvent(entries, { type: "text", delta: "最终结论" });

  const segments = groupActivitySegments({
    entries,
    calls,
    hasAnswerText: true,
  });

  assert.deepEqual(
    segments.map((seg) => seg.kind),
    [
      "tools", // call_1, call_2, call_3
      "progress", // call_4 transition
      "tools", // call_4 read_file p.2-4
      "crop", // crop_response once
      "steering", // cid:st_1
      "tools", // call_5 write_note (approval boundary)
      "approval", // APR_ID
      "tools", // call_6 search_project
      "answer", // final text
    ],
  );
  assert.equal(segments[0].key, "group:call_1");
  assert.equal(summarizeToolGroup(segments[0].calls).successText, "已查看目录、已检索 2 次");
  assert.equal(segments[1].message, "这次检索返回 2 条候选，接下来核对原文。");
  assert.equal(segments[2].calls[0].pageStart, 2);
  assert.equal(segments[2].calls[0].pageEnd, 4);
  assert.equal(segments.filter((s) => s.kind === "crop").length, 1);
  assert.equal(segments.filter((s) => s.kind === "progress").length, 1);
});

test("#102 失败计数永远可见，未证实动作（预演/拒绝/失效/断线/已批准未执行）绝不计入写入", () => {
  const mixed = [
    makeCall({ id: "c1", name: "search_project", status: "success", resultOk: true }),
    makeCall({ id: "c2", name: "search_project", status: "success", resultOk: true }),
    makeCall({
      id: "c3",
      name: "read_file",
      status: "error",
      resultOk: false,
      errorCode: "timeout",
    }),
    // 以下写入类操作均未获得 tool_result.ok === true，严禁计入“已写入/已应用”
    makeCall({ id: "c4", name: "write_note", status: "denied", resultOk: false }),
    makeCall({ id: "c5", name: "propose_studio", status: "approved_pending", resultOk: undefined }),
    makeCall({ id: "c6", name: "write_note", status: "stopped", resultOk: false }),
    makeCall({ id: "c7", name: "propose_studio", status: "error", resultOk: false }),
  ];

  const summary = summarizeToolGroup(mixed);
  assert.deepEqual(summary, {
    successText: "已检索 2 次",
    failureText: "2 个失败",
    otherText: "1 个未执行 · 1 个已停止 · 1 条待完成",
  });

  // 只有在 tool_result.ok === true 时才计入写入/应用
  const confirmedWrites = summarizeToolGroup([
    makeCall({ id: "w1", name: "write_note", status: "success", resultOk: true }),
    makeCall({ id: "w2", name: "propose_studio", status: "success", resultOk: true }),
  ]);
  assert.equal(confirmedWrites.successText, "已写入 1 篇笔记、已应用 1 组改动");

  // 已批准但在回执前停止 -> 绝不算写入
  let approvalCalls = applyPublicToolEvent([], {
    type: "approval_resolved",
    approval_id: APR_ID,
    call_id: "w3",
    tool: "write_note",
    approved: true,
  });
  approvalCalls = settlePublicToolCalls(approvalCalls, "stopped");
  assert.doesNotMatch(summarizeToolGroup(approvalCalls).successText, /已写入/);
});

test("#102 进行中命令实时显示、多条并发、展开 key 稳定性与 read_file 页码校验", () => {
  let calls = [];
  let entries = [];
  calls = applyPublicToolEvent(calls, {
    type: "tool_call",
    call_id: "c1",
    name: "list_files",
    arguments: {},
  });
  entries = appendActivityEvent(entries, { type: "tool_call", call_id: "c1" });
  calls = applyPublicToolEvent(calls, {
    type: "tool_result",
    call_id: "c1",
    name: "list_files",
    ok: true,
    summary: "已完成",
  });

  // 正在并发运行 2 条命令
  calls = applyPublicToolEvent(calls, {
    type: "tool_call",
    call_id: "c2",
    name: "search_project",
    arguments: {},
  });
  entries = appendActivityEvent(entries, { type: "tool_call", call_id: "c2" });
  calls = applyPublicToolEvent(calls, {
    type: "tool_call",
    call_id: "c3",
    name: "read_file",
    arguments: {},
    page_start: 3,
    page_end: 5,
  });
  entries = appendActivityEvent(entries, { type: "tool_call", call_id: "c3" });

  const whileRunning = groupActivitySegments({ entries, calls, hasAnswerText: false });
  assert.deepEqual(
    whileRunning.map((s) => s.kind),
    ["tools", "tool_running"],
  );
  assert.equal(whileRunning[0].key, "group:c1");
  assert.equal(whileRunning[1].calls.length, 2);
  const running = whileRunning[1].calls.map(formatCommandDisplay);
  assert.deepEqual(
    running.map((c) => c.command),
    ["search_project", "read_file"],
  );
  assert.equal(running[1].pageCompact, "p.3-5");

  // 完成后，c1..c3 合并为一组，但稳定 key 仍为 group:c1（用户已展开不会被自动合上）
  calls = applyPublicToolEvent(calls, {
    type: "tool_result",
    call_id: "c2",
    name: "search_project",
    ok: true,
    summary: "已完成",
  });
  calls = applyPublicToolEvent(calls, {
    type: "tool_result",
    call_id: "c3",
    name: "read_file",
    ok: true,
    summary: "已完成",
  });
  const afterDone = groupActivitySegments({ entries, calls, hasAnswerText: false });
  assert.equal(afterDone.length, 1);
  assert.equal(afterDone[0].kind, "tools");
  assert.equal(afterDone[0].calls.length, 3);
  assert.equal(afterDone[0].key, "group:c1");

  // 页码白名单严格校验
  const display = (range) =>
    formatCommandDisplay(
      applyPublicToolEvent([], {
        type: "tool_call",
        call_id: "read",
        name: "read_file",
        arguments: {},
        ...range,
      })[0],
    );
  const pages = display({ page_start: 2, page_end: 4 });
  assert.equal(pages.pageLabel, "第 2–4 页");
  assert.equal(display({ page_start: 3, page_end: 3 }).pageLabel, "第 3 页");
  assert.equal(pages.pageCompact, "p.2-4");
  for (const bad of [
    { page_start: 0, page_end: 2 },
    { page_start: -1, page_end: 2 },
    { page_start: 5, page_end: 2 },
    { page_start: "2", page_end: 4 },
    { page_start: true, page_end: 4 },
    { page_start: 1.5, page_end: 4 },
    { page_start: 1, page_end: 999_999 },
  ]) {
    assert.equal(display(bad).pageLabel, null);
    assert.equal(display(bad).pageCompact, null);
  }
});

test("#102 隐私边界：阻断未知命令、凭据、本地路径、JSON、私有推理与图像载荷", () => {
  assert.equal(formatCommandDisplay({ name: "bash_exec" }).command, "未知工具");
  assert.equal(formatCommandDisplay({ name: "list_files" }).command, "list_files");
  assert.equal(
    formatCommandDisplay({ name: "secret_internal_tool", pageStart: 1, pageEnd: 2 }).command,
    "未知工具",
  );
  assert.equal(
    formatCommandDisplay({ name: "search_project", pageStart: 1, pageEnd: 2 }).pageCompact,
    null,
  );

  for (const unsafe of [
    "Bearer sk-1234567890abcdef",
    "api_key=supersecret",
    "<think>私有推理</think>",
    '{"raw":"json"}',
    "读取 /Users/alice/secret.pdf",
    "C:\\Users\\alice\\key.pem",
    "data:image/png;base64,iVBORw0KGgo=",
  ]) {
    assert.equal(sanitizeProgressMessage(unsafe), undefined, unsafe);
  }
  assert.equal(
    sanitizeProgressMessage("这次列出了 2 篇文献，接下来检索相关段落。"),
    "这次列出了 2 篇文献，接下来检索相关段落。",
  );
});

test("#102 协议与断线重放：agent 携带 activity=true，重放帧去重不重复渲染，旧接口不受影响", async () => {
  assert.equal(
    buildStreamTurnUrl("sid", { resumable: true, trace: true, activity: true }),
    "/api/sessions/sid/turns/stream?resumable=true&trace=true&activity=true",
  );
  assert.equal(
    buildStreamTurnUrl("sid", { trace: true }),
    "/api/sessions/sid/turns/stream?trace=true",
  );

  const calls = [];
  const events = await Array.fromAsync(
    runResumableTurn(
      "sess-1",
      {
        content: "核对方法",
        mode: "agent",
        scope: "project",
        trace: true,
        resumable: true,
        activity: true,
      },
      {
        fetchImpl: async (url, init) => {
          calls.push({ url, method: init?.method ?? "GET" });
          if (calls.length === 1) {
            return sseResponse(
              [
                `id: ${RUN_A}:1\ndata: ${JSON.stringify({ type: "tool_call", call_id: "call_1", name: "list_files", arguments: {} })}\n\n`,
                `id: ${RUN_A}:2\ndata: ${JSON.stringify({ type: "tool_result", call_id: "call_1", name: "list_files", ok: true, summary: "已完成，共 2 篇" })}\n\n`,
                `id: ${RUN_A}:3\ndata: ${JSON.stringify({ type: "progress", call_id: "call_2", message: "这次列出了 2 篇文献，接下来检索相关段落。" })}\n\n`,
              ],
              { errorAfter: true },
            );
          }
          return sseResponse([
            // 服务端重放 #3，游标去重保证不会重复产出
            `id: ${RUN_A}:3\ndata: ${JSON.stringify({ type: "progress", call_id: "call_2", message: "这次列出了 2 篇文献，接下来检索相关段落。" })}\n\n`,
            `id: ${RUN_A}:4\ndata: ${JSON.stringify({ type: "crop_response" })}\n\n`,
            `id: ${RUN_A}:5\ndata: ${JSON.stringify({ type: "text", delta: "正式回答正文" })}\n\n`,
            `id: ${RUN_A}:6\ndata: ${JSON.stringify({
              type: "done",
              session: {
                id: "sess-1",
                project_id: "p1",
                title: "t",
                created_at: "t",
                updated_at: "t",
              },
              user: {
                id: "u1",
                session_id: "sess-1",
                role: "user",
                content: "问",
                refs: [],
                created_at: "t",
              },
              assistant: {
                id: "a1",
                session_id: "sess-1",
                role: "assistant",
                content: "正式回答正文",
                refs: [],
                created_at: "t",
              },
            })}\n\n`,
          ]);
        },
        reconnectDelaysMs: [0],
        sleepImpl: async () => {},
      },
    ),
  );

  assert.match(calls[0].url, /activity=true/);
  assert.equal(events.filter((e) => e.type === "progress").length, 1);
  assert.equal(events.filter((e) => e.type === "crop_response").length, 1);
  assert.deepEqual(
    events.filter((e) => e.type === "text").map((e) => e.delta),
    ["正式回答正文"],
  );
  // 确认 progress 绝不拼进最终回答 text
  assert.doesNotMatch(
    events
      .filter((e) => e.type === "text")
      .map((e) => e.delta)
      .join(""),
    /接下来检索/,
  );

  // 普通非 agent 流（无 activity）保持旧 URL
  const legacyUrls = [];
  const origFetch = globalThis.fetch;
  globalThis.fetch = async (url) => {
    legacyUrls.push(String(url));
    return sseResponse([`data: {"type":"text","delta":"旧版直答"}\n\n`], { runId: null });
  };
  try {
    const out = await Array.fromAsync(api.streamTurn("sess-1", { content: "你好", trace: true }));
    assert.deepEqual(out, [{ type: "text", delta: "旧版直答" }]);
    assert.equal(legacyUrls[0], "/api/sessions/sess-1/turns/stream?trace=true");
  } finally {
    globalThis.fetch = origFetch;
  }
});

test("#102/#23 持久历史只读边界、历史纠偏有界取回、会话隔离与去重停止文案", () => {
  // 1) 历史 RunDetail 只提取可证实 tool 节点，不虚构 progress/图像/审批
  const detail = {
    run_id: RUN_A,
    session_id: "sess-1",
    assistant_id: "asst-1",
    mode: "agent",
    status: "completed",
    started_at: "2026-12-29T10:00:00.000Z",
    ended_at: "2026-12-29T10:00:02.000Z",
    duration_ms: 2000,
    reason: null,
    truncated: false,
    nodes: [
      {
        node_id: RUN_A,
        parent_id: null,
        kind: "run",
        name: "run",
        status: "completed",
        started_at: "2026-12-29T10:00:00.000Z",
        ended_at: "2026-12-29T10:00:02.000Z",
        duration_ms: 2000,
        reason: null,
        tokens: null,
      },
      {
        node_id: "n1",
        parent_id: RUN_A,
        kind: "tool",
        name: "search_project",
        status: "completed",
        started_at: "2026-12-29T10:00:00.100Z",
        ended_at: "2026-12-29T10:00:00.400Z",
        duration_ms: 300,
        reason: null,
        tokens: null,
      },
      {
        node_id: "n2",
        parent_id: RUN_A,
        kind: "approval",
        name: "write_note",
        status: "rejected",
        started_at: "2026-12-29T10:00:00.500Z",
        ended_at: "2026-12-29T10:00:00.600Z",
        duration_ms: 100,
        reason: "user_rejected",
        tokens: null,
      },
      {
        node_id: "n3",
        parent_id: RUN_A,
        kind: "tool",
        name: "read_file",
        status: "failed",
        started_at: "2026-12-29T10:00:00.700Z",
        ended_at: "2026-12-29T10:00:00.900Z",
        duration_ms: 200,
        reason: "timeout",
        tokens: null,
      },
    ],
  };
  const histRecords = buildHistoricalToolRecords(detail);
  assert.equal(histRecords.length, 2);
  assert.deepEqual(
    histRecords.map((r) => formatCommandDisplay(r).command),
    ["search_project", "read_file"],
  );
  assert.deepEqual(summarizeToolGroup(histRecords), {
    successText: "已检索 1 次",
    failureText: "1 个失败",
    otherText: "",
  });
  const unknown = buildHistoricalToolRecords({
    nodes: [{ ...detail.nodes[1], name: "hidden_command" }],
  });
  assert.equal(formatCommandDisplay(unknown[0]).command, "未知工具");
  assert.equal(summarizeToolGroup(unknown).successText, "未知工具 1 次");

  // 2) 历史纠偏预取限流防 N+1，严格按 session_id 与 mode="agent" 隔离
  const runs = Array.from({ length: 10 }, (_, idx) => ({
    run_id: `00000000000${idx}`.slice(-12),
    session_id: idx === 9 ? "sess-other" : "sess-1",
    assistant_id: idx % 2 === 0 ? `asst-${idx}` : null,
    mode: idx === 8 ? "rag" : "agent",
    status: "completed",
    started_at: new Date(Date.parse("2026-12-29T10:00:00.000Z") + idx * 1000).toISOString(),
    ended_at: new Date(Date.parse("2026-12-29T10:00:01.000Z") + idx * 1000).toISOString(),
    duration_ms: 1000,
    reason: null,
    truncated: false,
  }));
  const prefetched = selectSteeringPrefetchRuns(runs, "sess-1", 5);
  assert.equal(prefetched.length, 5);
  assert.equal(
    prefetched.every((r) => r.session_id === "sess-1" && r.mode === "agent"),
    true,
  );
  assert.equal(prefetched[0].run_id, "000000000007");

  // 3) 历史纠偏只读投影：过滤跨 run 数据，已结束运行中残余 received 落为 unapplied（绝不伪造 applied）
  const readOnly = toReadOnlySteeringEntries(
    [
      {
        run_id: RUN_A,
        sequence: 2,
        status: "received",
        step: null,
        client_id: "c2",
        content: "补充看附录",
      },
      {
        run_id: RUN_A,
        sequence: 1,
        status: "applied",
        step: 3,
        client_id: "c1",
        content: "保留蓝色那个",
      },
      {
        run_id: RUN_B,
        sequence: 1,
        status: "applied",
        step: 1,
        client_id: "other",
        content: "另一轮敏感内容",
      },
    ],
    RUN_A,
    "completed",
  );
  assert.equal(readOnly.length, 2);
  assert.equal(readOnly[0].sequence, 1);
  assert.equal(readOnly[0].status, "applied");
  assert.equal(readOnly[0].step, 3);
  assert.equal(readOnly[0].content, "保留蓝色那个");
  assert.equal(readOnly[1].sequence, 2);
  assert.equal(readOnly[1].status, "unapplied");
  assert.equal(readOnly[1].step, null);

  // Timeline 仅展示状态与步号，绝不泄出用户原文或 client_id
  const tlSummary = summarizeSteeringForTimeline({ entries: readOnly, receiptsBySeq: {} });
  const tlLabel = formatTimelineSteeringLabel(tlSummary);
  assert.match(tlLabel, /已采用 1 条（第 3 步）/);
  assert.match(tlLabel, /结束未采用 1 条/);
  assert.doesNotMatch(tlLabel, /蓝色|附录|c1|c2/);

  // 4) 去重停止文案：只合成一句，且仅在确有断点时提示“进度已保存”
  assert.equal(
    deriveStopMessage({ stopped: true, stopSavedCheckpoint: true }),
    "已停止，进度已保存",
  );
  assert.equal(deriveStopMessage({ stopped: true, stopSavedCheckpoint: false }), "已停止");
  assert.equal(
    deriveStopMessage({ stopped: true, cancelState: "unconfirmed" }),
    "停止状态未确认，请核对历史",
  );
  assert.equal(
    deriveStopMessage({ stopped: true, stopSavedCheckpoint: true, hasVerifyNotice: true }),
    null,
  );
  assert.equal(deriveStopMessage({ stopped: false, stopSavedCheckpoint: true }), null);
});

test("#102 同一选区二次读图授权复位提示：非阻塞提示授权入口，不干扰普通文字/批注自动读取", () => {
  const binding = {
    fileId: "f1",
    fileName: "paper.pdf",
    isPdf: true,
    page: 2,
    sourceHash: "a".repeat(64),
    notesVersion: 2,
    selection: {
      page: 2,
      box: [0.1, 0.2, 0.4, 0.45],
      nativeRotation: 0,
      pageWidth: 612,
      pageHeight: 792,
    },
    selectedMarks: [],
    visualAllowOnce: false,
  };
  const allowedGuard = evaluateVisualConsentGuard({
    binding,
    modelSupportsVision: true,
    chatMode: "agent",
  });

  // 普通文字/批注提问不弹读图提示，无需勾选
  assert.equal(
    detectVisualIntentWithoutConsent({
      text: "总结第二页的核心方法与我的批注",
      binding,
      visualConsent: false,
      guard: allowedGuard,
      wasResetOnSameSelection: true,
    }),
    null,
  );

  // 用户主动要求看局部图且授权已复位 -> 给出明确授权入口提示
  const prompt = detectVisualIntentWithoutConsent({
    text: "再看看这个局部图里的蓝色曲线和图例",
    binding,
    visualConsent: false,
    guard: allowedGuard,
    wasResetOnSameSelection: true,
  });
  assert.ok(prompt);
  assert.equal(prompt.canAuthorize, true);
  assert.equal(prompt.wasReset, true);
  assert.match(prompt.message, /复位/);

  // 已授权后不再提示
  assert.equal(
    detectVisualIntentWithoutConsent({
      text: "再看看这个局部图里的蓝色曲线",
      binding,
      visualConsent: true,
      guard: allowedGuard,
      wasResetOnSameSelection: false,
    }),
    null,
  );

  // 模型无视觉能力时诚实告知并给设置入口
  const noVisionGuard = evaluateVisualConsentGuard({
    binding,
    modelSupportsVision: false,
    chatMode: "agent",
  });
  const noVisionPrompt = detectVisualIntentWithoutConsent({
    text: "帮我看图里的热图颜色",
    binding,
    visualConsent: false,
    guard: noVisionGuard,
  });
  assert.ok(noVisionPrompt);
  assert.equal(noVisionPrompt.canAuthorize, false);
  assert.equal(noVisionPrompt.openSettings, true);
});

test("#102 并发逆序完成保持调用顺序，重放帧复用原锚点", () => {
  const calls = ["running", "error", "running", "success"].map((status, i) =>
    makeCall({ id: String(i), status, resultOk: status === "success" }),
  );
  const entries = calls.reduce(
    (prev, call) => appendActivityEvent(prev, { type: "tool_call", call_id: call.id }),
    [],
  );
  assert.equal(appendActivityEvent(entries, { type: "tool_result", call_id: "1" }), entries);
  assert.equal(appendActivityEvent(entries, { type: "trace", call_id: "1" }), entries);
  assert.equal(appendActivityEvent(entries, { type: "reasoning", delta: "private" }), entries);
  const groups = groupActivitySegments({ calls, entries, hasAnswerText: true });
  assert.deepEqual(
    groups.map((group) => group.kind),
    ["tool_running", "tools", "tool_running", "tools", "answer"],
  );
  assert.deepEqual(
    groups.flatMap((group) => group.calls ?? []),
    calls,
  );
});

test("#102 仅在授权、当前文件、当前页、选区和底图一致时读取裁片，向内取整", () => {
  const binding = {
    fileId: "f1",
    isPdf: true,
    page: 2,
    sourceHash: "a".repeat(64),
    visualAllowOnce: true,
    selectedMarks: [],
    selection: {
      page: 2,
      box: [0.101, 0.201, 0.403, 0.459],
      nativeRotation: 0,
      pageWidth: 612,
      pageHeight: 792,
    },
  };
  const meta = { activeFileId: "f1", mode: "agent", readingBinding: binding };
  const draws = [];
  const image = {
    complete: true,
    naturalWidth: 501,
    naturalHeight: 701,
    getBoundingClientRect: () => ({ left: 0, top: 0, width: 1000, height: 1000 }),
  };
  const frame = {
    dataset: { pdfViewerPage: "2", pdfViewerRotation: "0" },
    closest: () => ({ getAttribute: () => "2" }),
    querySelector: () => image,
  };
  const rect = { left: 101, top: 201, right: 403, bottom: 459 };
  const marker = {
    dataset: { chatFileId: "f1" },
    closest: () => frame,
    getBoundingClientRect: () => rect,
  };
  const markers = [marker];
  const prev = globalThis.document;
  globalThis.document = {
    querySelectorAll: () => markers,
    createElement: () => ({
      getContext: () => ({ drawImage: (...args) => draws.push(args), getImageData: () => ({}) }),
    }),
  };
  try {
    assert.equal(captureLocalSelectionCrop(meta, false), undefined);
    assert.equal(captureLocalSelectionCrop(meta, true)?.page, 2);
    assert.deepEqual(draws[0].slice(0, 5), [image, 51, 141, 150, 180]);
    assert.ok(draws[0][7] <= 220 && draws[0][8] <= 148);
    for (const patch of [
      { visualAllowOnce: false },
      { fileId: "f2" },
      { page: 1 },
      { sourceHash: null },
      { selection: { ...binding.selection, box: [0, 0, 1, 1] } },
      { selection: { ...binding.selection, box: [NaN, 0, 0.1, 0.2] } },
    ]) {
      assert.equal(
        captureLocalSelectionCrop({ ...meta, readingBinding: { ...binding, ...patch } }, true),
        undefined,
      );
    }
    for (const change of [
      { target: marker.dataset, key: "chatFileId", value: "f2" },
      { target: frame.dataset, key: "pdfViewerPage", value: "1" },
      { target: frame.dataset, key: "pdfViewerRotation", value: "90" },
      { target: rect, key: "right", value: 415 },
      { target: image, key: "complete", value: false },
    ]) {
      const { target, key, value } = change;
      const before = target[key];
      target[key] = value;
      assert.equal(captureLocalSelectionCrop(meta, true), undefined);
      target[key] = before;
    }
    markers.push(marker);
    assert.equal(captureLocalSelectionCrop(meta, true), undefined);
    markers.length = 0;
    assert.equal(captureLocalSelectionCrop(meta, true), undefined);
    assert.equal(draws.length, 1);
  } finally {
    if (prev === undefined) delete globalThis.document;
    else globalThis.document = prev;
  }
});

test("#231 仅在完整成功批次且最终回答收尾时折叠过程", () => {
  const answer = { kind: "answer", key: "answer:main" };
  const progress = (key) => ({ kind: "progress", key, message: "核对公开摘要" });
  const tools = (...calls) => ({ kind: "tools", key: `group:${calls[0].id}`, calls });
  const done = [
    makeCall({ id: "fold-a", status: "success", resultOk: true, approvalId: undefined }),
    makeCall({ id: "fold-b", status: "success", resultOk: true, approvalId: undefined }),
  ];
  const success = [progress("p1"), tools(...done), progress("p2"), answer];
  const summary = completedActivitySummary(success);
  assert.equal(typeof summary, "string");
  assert.ok(summary.length > 0);

  const approval = { kind: "approval", key: "approval:a", approvalId: APR_ID, callId: "fold-a" };
  const crop = { kind: "crop", key: "crop:once" };
  const steering = { kind: "steering", key: "steering:s1", entryKey: "s1" };
  const negatives = [
    [tools(...done), answer], // 单一工具组
    [progress("p1"), tools(makeCall({ id: "only-one" })), progress("p2"), answer], // 调用不足
    [progress("p1"), tools(...done), steering, answer], // 追加指令
    [progress("p1"), tools(...done), approval, answer], // 审批
    [progress("p1"), tools(...done), crop, answer], // 图片步骤
    [
      progress("p1"),
      {
        kind: "tool_running",
        key: "run:a",
        calls: [makeCall({ id: "pending", status: "running", resultOk: undefined })],
      },
      progress("p2"),
      answer,
    ],
    [
      progress("p1"),
      tools(done[0], makeCall({ id: "failed", status: "error", resultOk: false })),
      progress("p2"),
      answer,
    ],
    [answer, progress("late")], // 回答后仍有步骤
    [progress("p1"), tools(...done), answer, answer], // answer 不唯一
    [
      progress("p1"),
      tools(
        done[0],
        makeCall({ id: "approved", status: "success", resultOk: true, approvalId: APR_ID }),
      ),
      progress("p2"),
      answer,
    ],
  ];
  for (const segments of negatives) assert.equal(completedActivitySummary(segments), undefined);
});
