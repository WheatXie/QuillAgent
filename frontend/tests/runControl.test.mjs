import assert from "node:assert/strict";
import test from "node:test";
import { api } from "../src/api.ts";
import { resolveSlashKeyAction } from "../src/shell/chatHubLogic.ts";
import { deriveInlineSummary } from "../src/shell/timelineModel.ts";
import {
  appendToDraftWithoutOverwrite,
  applySteeringPostFailure,
  deliverSteering,
  applySteeringSseEvent,
  beginSteeringSend,
  classifyRootTrace,
  createSseParser,
  createSteeringClientId,
  describeStreamInvalidReason,
  EMPTY_STEERING_STATE,
  formatTimelineSteeringLabel,
  isConfirmedStopStatus,
  reconcileSteeringHistory,
  resolveCancelOutcome,
  prepareSteering,
  runResumableTurn,
  settleSteeringOnRunEnd,
  shouldRestoreDraftOnFailure,
  STEERING_CLIENT_ID_PATTERN,
  summarizeSteeringForTimeline,
  validateSteeringSubmit,
} from "../src/shell/runControl.ts";

const RUN_A = "a1b2c3d4e5f6";
const RUN_B = "f6e5d4c3b2a1";
const APR_ID = "apr_0123456789abcdef0123456789abcdef";

function makeRun(overrides = {}) {
  return {
    run_id: RUN_A,
    session_id: "sess-1",
    assistant_id: null,
    mode: "agent",
    status: "running",
    started_at: "2026-12-29T10:00:00.000Z",
    ended_at: null,
    duration_ms: 100,
    reason: null,
    truncated: false,
    ...overrides,
  };
}

function makeNode(overrides = {}) {
  return {
    node_id: RUN_A,
    parent_id: null,
    kind: "run",
    name: "run",
    status: "running",
    started_at: "2026-12-29T10:00:00.000Z",
    ended_at: null,
    duration_ms: 100,
    reason: null,
    tokens: null,
    ...overrides,
  };
}

function streamFromChunks(chunks, { errorAfter = false } = {}) {
  const encoder = new TextEncoder();
  let index = 0;
  return new ReadableStream(
    {
      pull(controller) {
        if (index < chunks.length) {
          const chunk = chunks[index];
          index += 1;
          controller.enqueue(typeof chunk === "string" ? encoder.encode(chunk) : chunk);
          return;
        }
        if (errorAfter) {
          controller.error(new TypeError("network drop"));
        } else {
          controller.close();
        }
      },
    },
    { highWaterMark: 0 },
  );
}

function sseResponse(chunks, { runId = RUN_A, status = 200, errorAfter = false } = {}) {
  const headers = new Headers({ "content-type": "text/event-stream" });
  if (runId) headers.set("X-Run-ID", runId);
  return new Response(streamFromChunks(chunks, { errorAfter }), { status, headers });
}

test("#23 SSE 解析：跨包拆切、多字节 UTF-8、CRLF/多行 data、心跳忽略与半帧丢弃", () => {
  const parser = createSseParser();
  const encoder = new TextEncoder();

  // 把中文多字节字符拆在两个 Uint8Array 之间，同时混用 CRLF 与 : ping 心跳
  const full = encoder.encode(
    `: ping\r\n\r\nid: ${RUN_A}:1\r\ndata: {"type":"text",\r\ndata: "delta":"保留蓝色那个"}\r\n\r\nid: ${RUN_A}:2\ndata: {"type":"text","delta":"半截`,
  );
  const frames = [];
  for (let i = 0; i < full.length; i += 3) {
    frames.push(...parser.push(full.slice(i, i + 3)));
  }

  assert.equal(frames.length, 1);
  assert.equal(frames[0].id, `${RUN_A}:1`);
  assert.deepEqual(JSON.parse(frames[0].data), { type: "text", delta: "保留蓝色那个" });
  // 第二帧未以空行闭合，属于半帧，finish 时必须丢弃且绝不产出
  assert.equal(parser.hasTrailingPartial(), true);
  parser.finish();
  assert.equal(parser.hasTrailingPartial(), false);
});

test("#106 响应丢失先核对，未决只许原号原文重试，收件或明确拒收后再分配", async (t) => {
  const form = prepareSteering(EMPTY_STEERING_STATE, "  看图 2\n");
  assert.equal(form.client_sequence, 1);
  const calls = [];
  const posts = [];
  const row = { ...form, run_id: RUN_A, sequence: 1, status: "received", step: null };
  t.mock.method(globalThis, "fetch", async (_, init) => {
    calls.push(init.method);
    if (init.method === "POST") {
      posts.push(JSON.parse(init.body));
      if (posts.length === 2) return Response.json({ code: 40941 }, { status: 409 });
      throw new Error("响应丢失");
    }
    return Response.json(calls.length === 2 ? [] : [row]);
  });
  let state = beginSteeringSend(EMPTY_STEERING_STATE, form);
  const lost = await deliverSteering("sess-1", RUN_A, form);
  assert.equal(lost.retryable, true);
  state = applySteeringPostFailure(state, form.client_id, lost.error, lost.retryable);
  assert.equal(prepareSteering(state, "看图 2"), null);
  const retry = prepareSteering(state, form.content, state.entries[0]);
  assert.deepEqual(retry, form);
  state = beginSteeringSend(state, retry);
  const found = await deliverSteering("sess-1", RUN_A, retry, true);
  assert.deepEqual(posts, [form, form]);
  assert.deepEqual(calls, ["POST", "GET", "POST", "GET"]);
  assert.equal(found.error, undefined);
  state = reconcileSteeringHistory(state, found.items, RUN_A);
  assert.equal(state.entries[0].status, "received");
  state = reconcileSteeringHistory(
    state,
    [{ ...row, content: "异文", status: "applied", step: 3 }],
    RUN_A,
  );
  assert.equal(state.entries[0].status, "received");
  const next = prepareSteering(state, "另一条");
  assert.equal(next.client_sequence, 2);
  state = beginSteeringSend(state, next);
  state = applySteeringPostFailure(state, next.client_id, "超过字数限制", false);
  const edited = prepareSteering(state, "精简后");
  assert.equal(edited.client_sequence, 2);
  assert.notEqual(edited.client_id, next.client_id);
  assert.equal(prepareSteering(EMPTY_STEERING_STATE, "新轮").client_sequence, 1);
  assert.equal(appendToDraftWithoutOverwrite("新草稿 ", form.content), "新草稿 \n  看图 2\n");
});

test("#106 同号异文或同键异号不绑定本地原文，缺号终态不受迟到回执影响", async (t) => {
  const form = prepareSteering(EMPTY_STEERING_STATE, "原文");
  const event = {
    type: "steering",
    run_id: RUN_A,
    sequence: 2,
    status: "unapplied",
    missing_sequence: 1,
    step: null,
  };
  const row = { ...form, ...event, status: "received", missing_sequence: undefined };
  t.mock.method(globalThis, "fetch", async (_, init) =>
    init.method === "POST" ? Response.json({ code: 40942 }, { status: 409 }) : Response.json([row]),
  );
  const result = await deliverSteering("sess-1", RUN_A, form);
  assert.equal(result.retryable, false);
  assert.match(result.error, /冲突/);
  let state = beginSteeringSend(EMPTY_STEERING_STATE, form);
  state = applySteeringSseEvent(state, event, RUN_A);
  state = reconcileSteeringHistory(state, result.items, RUN_A);
  state = applySteeringPostFailure(state, form.client_id, result.error, false);
  assert.equal(state.entries[0].missing_sequence, 1);
  assert.equal(state.entries[0].status, "unapplied");
  state = reconcileSteeringHistory(
    beginSteeringSend(EMPTY_STEERING_STATE, form),
    [{ ...row, sequence: 1, content: "其他原文", status: "applied", step: 3 }],
    RUN_A,
  );
  assert.equal(state.entries[0].content, "其他原文");
  assert.equal(state.entries[1].status, "sending");
  assert.equal(state.entries[1].content, form.content);
  assert.notEqual(state.entries[0].key, state.entries[1].key);
});

test("#106 明确缺号提示停止与未采用，保留原文供手工处理", async (t) => {
  t.mock.method(globalThis, "fetch", async () => Response.json({ code: 40951 }, { status: 409 }));
  const form = prepareSteering(EMPTY_STEERING_STATE, "原文");
  const result = await deliverSteering("sess-1", RUN_A, form);
  assert.match(result.error, /缺少前序.*停止.*未采用/);
  assert.equal(result.retryable, false);
});

test("#23 纠偏幂等、SSE/POST/GET 乱序不回退、未采用不伪造、中文草稿与慢响应保护", () => {
  const cid = createSteeringClientId();
  assert.match(cid, STEERING_CLIENT_ID_PATTERN);

  const form = { client_id: cid, client_sequence: 1, content: "保留蓝色那个，只改另一处" };
  let state = beginSteeringSend(EMPTY_STEERING_STATE, form);
  // SSE applied 先于 POST received 到达：绝不能从已采用回退到已接收
  state = applySteeringSseEvent(
    state,
    { type: "steering", run_id: RUN_A, sequence: 1, status: "applied", step: 2 },
    RUN_A,
  );
  // 跨 run_id 的 SSE 事件必须忽略
  state = applySteeringSseEvent(
    state,
    { type: "steering", run_id: RUN_B, sequence: 1, status: "unapplied", step: null },
    RUN_A,
  );
  assert.equal(state.entries[0].status, "sending");
  state = reconcileSteeringHistory(state, [
    {
      ...form,
      run_id: RUN_A,
      sequence: 1,
      status: "received",
      step: null,
    },
  ]);
  assert.equal(state.entries[0].status, "applied");
  assert.equal(state.entries[0].step, 2);
  assert.equal(state.entries[0].sequence, 1);

  // 后续乱序到达旧的 received / unapplied 或 GET 返回旧状态时仍保持 applied 第 2 步
  state = applySteeringSseEvent(
    state,
    { type: "steering", run_id: RUN_A, sequence: 1, status: "received", step: null },
    RUN_A,
  );
  state = reconcileSteeringHistory(
    state,
    [
      {
        run_id: RUN_A,
        sequence: 1,
        status: "unapplied",
        step: null,
        client_id: cid,
        content: "保留蓝色那个，只改另一处",
      },
      {
        run_id: RUN_B,
        sequence: 2,
        status: "applied",
        step: 5,
        client_id: "other-run",
        content: "跨轮串入内容",
      },
    ],
    RUN_A,
  );
  assert.equal(state.entries.length, 1);
  assert.equal(state.entries[0].status, "applied");
  assert.equal(state.entries[0].step, 2);

  // 未被模型采用的第二条在运行结束时落为 unapplied，绝不伪造 applied
  const next = prepareSteering(state, "补充看下表 3");
  assert.equal(next.client_sequence, 2);
  state = beginSteeringSend(state, next);
  state = reconcileSteeringHistory(state, [
    {
      ...next,
      run_id: RUN_A,
      sequence: 2,
      status: "received",
      step: null,
    },
  ]);
  state = settleSteeringOnRunEnd(state);
  assert.equal(state.entries[1].status, "unapplied");
  assert.equal(state.entries[1].step, null);

  // POST 失败不会覆盖已由 SSE/GET 确认的记录
  state = applySteeringPostFailure(state, cid, "超时", true);
  assert.equal(state.entries[0].status, "applied");

  // Timeline 脱敏摘要只给状态与步数，绝不含用户原文或 client_id
  const summary = summarizeSteeringForTimeline(state);
  assert.deepEqual(summary, {
    total: 2,
    received: 0,
    applied: 1,
    unapplied: 1,
    appliedSteps: [2],
  });
  const label = formatTimelineSteeringLabel(summary);
  assert.match(label, /已采用 1 条（第 2 步）/);
  assert.match(label, /结束未采用 1 条/);
  assert.doesNotMatch(label, /蓝色|表 3|st_/);

  // 慢响应失败草稿保护：用户已写新草稿或已切换会话时绝不覆盖新草稿
  assert.equal(
    shouldRestoreDraftOnFailure({
      activeSessionId: "sess-1",
      originSessionId: "sess-1",
      currentDraft: "",
    }),
    true,
  );
  assert.equal(
    shouldRestoreDraftOnFailure({
      activeSessionId: "sess-1",
      originSessionId: "sess-1",
      currentDraft: "用户刚写的新草稿",
    }),
    false,
  );
  assert.equal(
    shouldRestoreDraftOnFailure({
      activeSessionId: "sess-2",
      originSessionId: "sess-1",
      currentDraft: "",
    }),
    false,
  );
  assert.equal(appendToDraftWithoutOverwrite("已有草稿", "回填内容"), "已有草稿\n回填内容");
  assert.equal(appendToDraftWithoutOverwrite("", "回填内容"), "回填内容");
});

test("#23 纠偏前置守卫与中文输入法/Shift+Enter：附件、斜杠、读图授权、断线、停止中均不暗中转投", () => {
  const baseGuard = {
    sessionId: "sess-1",
    runId: RUN_A,
    mode: "agent",
    resumable: true,
    connectionState: "live",
    cancelState: "idle",
    streamDone: false,
    inFlight: false,
    content: "保留蓝色那个\n只改另一处",
    hasAttachments: false,
    hasSlashTrigger: false,
    hasVisualConsent: false,
    existingCount: 0,
  };

  assert.equal(validateSteeringSubmit(baseGuard).ok, true);
  assert.equal(validateSteeringSubmit({ ...baseGuard, hasAttachments: true }).ok, false);
  assert.equal(validateSteeringSubmit({ ...baseGuard, hasSlashTrigger: true }).ok, false);
  assert.equal(validateSteeringSubmit({ ...baseGuard, hasVisualConsent: true }).ok, false);
  assert.equal(validateSteeringSubmit({ ...baseGuard, connectionState: "reconnecting" }).ok, false);
  assert.equal(validateSteeringSubmit({ ...baseGuard, connectionState: "invalid" }).ok, false);
  assert.equal(validateSteeringSubmit({ ...baseGuard, cancelState: "cancelling" }).ok, false);
  assert.equal(validateSteeringSubmit({ ...baseGuard, mode: "rag" }).ok, false);
  assert.equal(validateSteeringSubmit({ ...baseGuard, runId: null }).ok, false);
  assert.equal(validateSteeringSubmit({ ...baseGuard, content: "   " }).ok, false);
  assert.equal(validateSteeringSubmit({ ...baseGuard, content: "字".repeat(2001) }).ok, false);
  assert.equal(validateSteeringSubmit({ ...baseGuard, existingCount: 16 }).ok, false);

  // 运行中 Enter -> steer，Shift+Enter 换行，中文输入法合成期忽略
  assert.deepEqual(
    resolveSlashKeyAction({
      key: "Enter",
      shiftKey: false,
      isComposing: false,
      menuOpen: false,
      itemCount: 0,
      activeIndex: 0,
      busy: true,
      allowSteer: true,
    }),
    { type: "steer" },
  );
  assert.deepEqual(
    resolveSlashKeyAction({
      key: "Enter",
      shiftKey: true,
      isComposing: false,
      menuOpen: false,
      itemCount: 0,
      activeIndex: 0,
      busy: true,
      allowSteer: true,
    }),
    { type: "passthrough" },
  );
  assert.deepEqual(
    resolveSlashKeyAction({
      key: "Enter",
      shiftKey: false,
      isComposing: true,
      menuOpen: false,
      itemCount: 0,
      activeIndex: 0,
      busy: true,
      allowSteer: true,
    }),
    { type: "ignore" },
  );
});

test("#23 断线丢半帧续流去重：仅发一次 POST，GET 按最后完整游标续接且零重复输出", async () => {
  const calls = [];
  const fetchImpl = async (url, init) => {
    calls.push({ url, method: init?.method ?? "GET", headers: init?.headers ?? {} });
    if (calls.length === 1) {
      // 收到 1 帧完整 tool_call 与 1 帧半截断帧后网络中断
      return sseResponse(
        [
          `id: ${RUN_A}:1\ndata: ${JSON.stringify({ type: "trace", run: makeRun(), node: makeNode() })}\n\n`,
          `id: ${RUN_A}:2\ndata: ${JSON.stringify({ type: "tool_call", call_id: "c1", name: "search_project", arguments: {} })}\n\n`,
          `id: ${RUN_A}:3\ndata: {"type":"text","delta":"半截断帧`,
        ],
        { errorAfter: true },
      );
    }
    // 第二次 GET 重连：即使服务端重放了 2，也应去重，只产出 3 和 4
    return sseResponse([
      `: ping\n\n`,
      `id: ${RUN_A}:2\ndata: ${JSON.stringify({ type: "tool_call", call_id: "c1", name: "search_project", arguments: {} })}\n\n`,
      `id: ${RUN_A}:3\ndata: ${JSON.stringify({ type: "text", delta: "最终答案" })}\n\n`,
      `id: ${RUN_A}:4\ndata: ${JSON.stringify({
        type: "done",
        session: {
          id: "sess-1",
          project_id: "p1",
          title: "测试",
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
          content: "最终答案",
          refs: [],
          created_at: "t",
        },
      })}\n\n`,
    ]);
  };

  const events = await Array.fromAsync(
    runResumableTurn(
      "sess-1",
      { content: "问", mode: "agent", scope: "project", trace: true, resumable: true },
      {
        fetchImpl,
        reconnectDelaysMs: [0, 0],
        sleepImpl: async () => {},
      },
    ),
  );

  // 绝不再次 POST；GET 必须从上一个完整 id (RUN_A:2) 续接
  assert.equal(calls.length, 2);
  assert.equal(calls[0].method, "POST");
  assert.match(calls[0].url, /\?resumable=true&trace=true$/);
  assert.equal(calls[1].method, "GET");
  assert.equal(
    calls[1].url,
    `/api/sessions/sess-1/runs/${RUN_A}/events?cursor=${encodeURIComponent(`${RUN_A}:2`)}`,
  );
  assert.equal(calls[1].headers["Last-Event-ID"], `${RUN_A}:2`);

  // 去重检查：tool_call 仅出现 1 次，text 仅出现 1 次且不含半帧
  assert.equal(events.filter((e) => e.type === "tool_call").length, 1);
  assert.deepEqual(
    events.filter((e) => e.type === "text").map((e) => e.delta),
    ["最终答案"],
  );
  assert.equal(events.filter((e) => e.type === "stream_disconnected").length, 1);
  assert.equal(events.filter((e) => e.type === "stream_reconnected").length, 1);
  assert.equal(events.at(-1)?.type, "done");
});

test("#23 审批断线冻结与游标回退重验：重送同 id 更新解冻同卡；已解决跳号跳过；失效不解冻", async () => {
  // 场景 A：断线前最后收到未决 approval_required (#2)，重连退回 #1，服务端重验后重送 #2 -> approval_reverified
  const callsA = [];
  const eventsA = await Array.fromAsync(
    runResumableTurn(
      "sess-1",
      {
        content: "修改批注",
        mode: "agent",
        scope: "file",
        file_id: "f1",
        resumable: true,
        trace: true,
      },
      {
        fetchImpl: async (url, init) => {
          callsA.push({ url, method: init?.method ?? "GET" });
          if (callsA.length === 1) {
            return sseResponse(
              [
                `id: ${RUN_A}:1\ndata: ${JSON.stringify({ type: "trace", run: makeRun(), node: makeNode() })}\n\n`,
                `id: ${RUN_A}:2\ndata: ${JSON.stringify({
                  type: "approval_required",
                  approval_id: APR_ID,
                  call_id: "call_1",
                  tool: "run_python",
                  arguments: { code: "print(1)" },
                  reason: "核对代码",
                })}\n\n`,
              ],
              { errorAfter: true },
            );
          }
          return sseResponse([
            `id: ${RUN_A}:2\ndata: ${JSON.stringify({
              type: "approval_required",
              approval_id: APR_ID,
              call_id: "call_1",
              tool: "run_python",
              arguments: { code: "print(1)" },
              reason: "核对代码",
            })}\n\n`,
            `id: ${RUN_A}:3\ndata: ${JSON.stringify({
              type: "approval_resolved",
              approval_id: APR_ID,
              call_id: "call_1",
              tool: "run_python",
              approved: true,
            })}\n\n`,
            `id: ${RUN_A}:4\ndata: ${JSON.stringify({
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
                content: "修改批注",
                refs: [],
                created_at: "t",
              },
              assistant: {
                id: "a1",
                session_id: "sess-1",
                role: "assistant",
                content: "完成",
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
  assert.equal(
    callsA[1].url,
    `/api/sessions/sess-1/runs/${RUN_A}/events?cursor=${encodeURIComponent(`${RUN_A}:1`)}`,
  );
  assert.equal(eventsA.filter((e) => e.type === "approval_required").length, 1);
  assert.equal(eventsA.filter((e) => e.type === "approval_reverified").length, 1);
  assert.equal(eventsA.filter((e) => e.type === "approval_resolved").length, 1);

  // 场景 B：断线期间审批已解决，服务端刻意略过 #2（跳号直接发 #3 approval_resolved）
  const eventsB = await Array.fromAsync(
    runResumableTurn(
      "sess-1",
      {
        content: "修改批注",
        mode: "agent",
        scope: "file",
        file_id: "f1",
        resumable: true,
        trace: true,
      },
      {
        fetchImpl: async (_url, init) => {
          if ((init?.method ?? "GET") === "POST") {
            return sseResponse(
              [
                `id: ${RUN_A}:1\ndata: ${JSON.stringify({ type: "trace", run: makeRun(), node: makeNode() })}\n\n`,
                `id: ${RUN_A}:2\ndata: ${JSON.stringify({
                  type: "approval_required",
                  approval_id: APR_ID,
                  call_id: "call_1",
                  tool: "run_python",
                  arguments: { code: "print(1)" },
                  reason: "核对代码",
                })}\n\n`,
              ],
              { errorAfter: true },
            );
          }
          // 跳过 #2，直接跳号到 #3 与 #4
          return sseResponse([
            `id: ${RUN_A}:3\ndata: ${JSON.stringify({
              type: "approval_resolved",
              approval_id: APR_ID,
              call_id: "call_1",
              tool: "run_python",
              approved: false,
            })}\n\n`,
            `id: ${RUN_A}:4\ndata: ${JSON.stringify({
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
                content: "修改批注",
                refs: [],
                created_at: "t",
              },
              assistant: {
                id: "a1",
                session_id: "sess-1",
                role: "assistant",
                content: "已取消操作",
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
  assert.equal(eventsB.filter((e) => e.type === "approval_reverified").length, 0);
  assert.equal(eventsB.filter((e) => e.type === "approval_resolved").length, 1);
  assert.equal(eventsB.at(-1)?.type, "done");

  // 场景 C：重连时服务端返回 event: stream_invalid (approval_expired) -> 立刻停止，不自动重试，不解冻
  let getCount = 0;
  const eventsC = await Array.fromAsync(
    runResumableTurn(
      "sess-1",
      {
        content: "修改批注",
        mode: "agent",
        scope: "file",
        file_id: "f1",
        resumable: true,
        trace: true,
      },
      {
        fetchImpl: async (_url, init) => {
          if ((init?.method ?? "GET") === "POST") {
            return sseResponse(
              [
                `id: ${RUN_A}:1\ndata: ${JSON.stringify({
                  type: "approval_required",
                  approval_id: APR_ID,
                  call_id: "call_1",
                  tool: "run_python",
                  arguments: { code: "print(1)" },
                  reason: "核对代码",
                })}\n\n`,
              ],
              { errorAfter: true },
            );
          }
          getCount += 1;
          return sseResponse([
            `event: stream_invalid\ndata: ${JSON.stringify({
              type: "stream_invalid",
              run_id: RUN_A,
              reason: "approval_expired",
              status: "running",
              node: "approval",
              message: "续接边界已失效",
            })}\n\n`,
          ]);
        },
        reconnectDelaysMs: [0, 0, 0],
        sleepImpl: async () => {},
      },
    ),
  );
  assert.equal(getCount, 1);
  assert.equal(eventsC.filter((e) => e.type === "approval_reverified").length, 0);
  assert.equal(eventsC.at(-1)?.type, "stream_invalid");
  assert.equal(eventsC.at(-1)?.reason, "approval_expired");
});

test("#23 不可重试 4xx 与重连上限立刻停止，绝不自动重新 POST", async () => {
  const calls = [];
  const events404 = await Array.fromAsync(
    runResumableTurn(
      "sess-1",
      { content: "问", mode: "agent", scope: "project", resumable: true, trace: true },
      {
        fetchImpl: async (url, init) => {
          calls.push({ url, method: init?.method ?? "GET" });
          if (calls.length === 1) {
            return sseResponse(
              [
                `id: ${RUN_A}:1\ndata: ${JSON.stringify({ type: "trace", run: makeRun(), node: makeNode() })}\n\n`,
              ],
              { errorAfter: true },
            );
          }
          return new Response(JSON.stringify({ message: "运行不存在" }), { status: 404 });
        },
        reconnectDelaysMs: [0, 0, 0],
        sleepImpl: async () => {},
      },
    ),
  );
  assert.equal(calls.filter((c) => c.method === "POST").length, 1);
  assert.equal(calls.filter((c) => c.method === "GET").length, 1);
  assert.equal(events404.at(-1)?.type, "stream_invalid");
  assert.equal(events404.at(-1)?.reason, "http_error");
});

test("#23 真实停止终态与竞态：paused+cancelled 显示已保存，超时/子步骤取消不误判，completed 等 done", async () => {
  // 1) 分类器单元测试
  assert.equal(
    classifyRootTrace(
      makeRun({ status: "paused", reason: "cancelled" }),
      makeNode({ kind: "run", status: "paused", reason: "cancelled" }),
      RUN_A,
    ),
    "stopped_saved",
  );
  assert.equal(
    classifyRootTrace(
      makeRun({ status: "paused", reason: "timeout" }),
      makeNode({ kind: "run", status: "paused", reason: "timeout" }),
      RUN_A,
    ),
    "paused_other",
  );
  // 子步骤 model cancelled 但 run 仍 running：绝不算终态
  assert.equal(
    classifyRootTrace(
      makeRun({ status: "running" }),
      makeNode({ node_id: "m1", kind: "model", status: "cancelled", reason: "cancelled" }),
      RUN_A,
    ),
    null,
  );
  // run.completed 后仍需等待 done
  assert.equal(
    classifyRootTrace(
      makeRun({ status: "completed" }),
      makeNode({ kind: "run", status: "completed" }),
      RUN_A,
    ),
    "completed_awaiting_done",
  );
  // 跨 run_id 忽略
  assert.equal(
    classifyRootTrace(
      makeRun({ run_id: RUN_B, status: "cancelled" }),
      makeNode({ node_id: RUN_B, kind: "run", status: "cancelled" }),
      RUN_A,
    ),
    null,
  );

  assert.equal(isConfirmedStopStatus("paused", "cancelled"), true);
  assert.equal(isConfirmedStopStatus("cancelled", "cancelled"), true);
  assert.equal(isConfirmedStopStatus("paused", "timeout"), false);
  assert.equal(isConfirmedStopStatus("completed", null), false);

  // 内联摘要区分 paused+cancelled 与 paused+timeout
  const savedStopSummary = deriveInlineSummary({
    run: makeRun({ status: "paused", reason: "cancelled" }),
    steps: [],
    calls: [],
    live: false,
    stopped: true,
    durationMs: 500,
  });
  assert.equal(savedStopSummary.statusLabel, "已停止");
  assert.equal(savedStopSummary.headline, "已停止，进度已保存");

  const timeoutPausedSummary = deriveInlineSummary({
    run: makeRun({ status: "paused", reason: "timeout" }),
    steps: [],
    calls: [],
    live: false,
    stopped: false,
    durationMs: 500,
  });
  assert.equal(timeoutPausedSummary.statusLabel, "已暂停");
  assert.match(timeoutPausedSummary.headline, /超时/);

  // 2) 流式端到端：child model cancelled (run running) 后收到 root paused+cancelled，自然 EOF -> run_stopped(savedCheckpoint: true)，绝不重连也不等 done
  let requests = 0;
  const stoppedEvents = await Array.fromAsync(
    runResumableTurn(
      "sess-1",
      { content: "长任务", mode: "agent", scope: "project", resumable: true, trace: true },
      {
        fetchImpl: async () => {
          requests += 1;
          return sseResponse([
            `id: ${RUN_A}:1\ndata: ${JSON.stringify({
              type: "trace",
              run: makeRun({ status: "running" }),
              node: makeNode({
                node_id: "m1",
                kind: "model",
                status: "cancelled",
                reason: "cancelled",
              }),
            })}\n\n`,
            `id: ${RUN_A}:2\ndata: ${JSON.stringify({
              type: "trace",
              run: makeRun({ status: "paused", reason: "cancelled" }),
              node: makeNode({ kind: "run", status: "paused", reason: "cancelled" }),
            })}\n\n`,
          ]);
        },
        reconnectDelaysMs: [0],
        sleepImpl: async () => {},
      },
    ),
  );
  assert.equal(requests, 1);
  assert.equal(stoppedEvents.at(-1)?.type, "run_stopped");
  assert.equal(stoppedEvents.at(-1)?.savedCheckpoint, true);

  // 3) run.completed 后若在 done 前断线，必须 GET 续接拿到真正的 done，绝不提前伪造完成
  let completedCalls = 0;
  const completedEvents = await Array.fromAsync(
    runResumableTurn(
      "sess-1",
      { content: "问", mode: "agent", scope: "project", resumable: true, trace: true },
      {
        fetchImpl: async () => {
          completedCalls += 1;
          if (completedCalls === 1) {
            return sseResponse([
              `id: ${RUN_A}:1\ndata: ${JSON.stringify({
                type: "trace",
                run: makeRun({ status: "completed" }),
                node: makeNode({ kind: "run", status: "completed" }),
              })}\n\n`,
            ]);
          }
          return sseResponse([
            `id: ${RUN_A}:2\ndata: ${JSON.stringify({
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
                content: "真实落库回答",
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
  assert.equal(completedCalls, 2);
  assert.equal(completedEvents.at(-1)?.type, "done");
  assert.equal(completedEvents.at(-1)?.assistant.content, "真实落库回答");

  // 4) cancel 请求结果分类：409 settling、404 already_ended、网络失败均分开呈现
  assert.equal(resolveCancelOutcome({ ok: true }).kind, "accepted");
  assert.equal(
    resolveCancelOutcome({ ok: false, error: { status: 409, message: "正在提交" } }).kind,
    "settling",
  );
  assert.equal(
    resolveCancelOutcome({ ok: false, error: { status: 404, message: "运行不存在" } }).kind,
    "already_ended",
  );
  assert.equal(resolveCancelOutcome({ ok: false, error: new Error("timeout") }).kind, "failed");
});

test("#23 API 线协议：steerRun POST/GET 与 resumable 参数编码正确且兼容旧 SSE", async (t) => {
  const calls = [];
  t.mock.method(globalThis, "fetch", async (url, init) => {
    calls.push({
      url,
      method: init?.method ?? "GET",
      body: init?.body ? JSON.parse(init.body) : null,
    });
    if (String(url).includes("/steer") && init?.method === "POST") {
      return new Response(
        JSON.stringify({ run_id: RUN_A, sequence: 1, status: "received", step: null }),
        { headers: { "content-type": "application/json" } },
      );
    }
    if (String(url).includes("/steer")) {
      return new Response(
        JSON.stringify([
          {
            run_id: RUN_A,
            sequence: 1,
            status: "applied",
            step: 2,
            client_id: "cid_1",
            content: "保留蓝色那个",
          },
        ]),
        { headers: { "content-type": "application/json" } },
      );
    }
    return sseResponse([`data: {"type":"text","delta":"旧流兼容"}\n\n`], { runId: null });
  });

  const postReceipt = await api.steerRun("sess-1", RUN_A, {
    client_id: "cid_1",
    client_sequence: 1,
    content: "保留蓝色那个",
  });
  assert.equal(calls[0].body.client_sequence, 1);
  assert.equal(postReceipt.sequence, 1);
  assert.equal(postReceipt.status, "received");

  const list = await api.listSteering("sess-1", RUN_A);
  assert.equal(list[0].status, "applied");
  assert.equal(list[0].step, 2);

  const legacy = await Array.fromAsync(
    api.streamTurn("sess-1", { content: "普通问答", trace: true }),
  );
  assert.deepEqual(legacy, [{ type: "text", delta: "旧流兼容" }]);
  assert.equal(calls[2].url, "/api/sessions/sess-1/turns/stream?trace=true");
});

test("#23 首次 GET 失败后按原游标恢复，且不把失败 GET 误判为正常 EOF", async () => {
  // 场景 A：首次 GET 返回 503 后，第二次 GET 仍携带断线前的完整游标并恢复完成
  const callsA = [];
  const eventsA = await Array.fromAsync(
    runResumableTurn(
      "sess-1",
      { content: "问", mode: "agent", scope: "project", resumable: true, trace: true },
      {
        fetchImpl: async (url, init) => {
          callsA.push({ url, method: init?.method ?? "GET", headers: init?.headers ?? {} });
          if (callsA.length === 1) {
            return sseResponse(
              [
                `id: ${RUN_A}:1\ndata: ${JSON.stringify({ type: "trace", run: makeRun(), node: makeNode() })}\n\n`,
                `id: ${RUN_A}:2\ndata: ${JSON.stringify({ type: "tool_call", call_id: "c1", name: "search_project", arguments: {} })}\n\n`,
              ],
              { errorAfter: true },
            );
          }
          if (callsA.length === 2) {
            return new Response("upstream busy", { status: 503 });
          }
          return sseResponse([
            `id: ${RUN_A}:3\ndata: ${JSON.stringify({ type: "text", delta: "恢复成功" })}\n\n`,
            `id: ${RUN_A}:4\ndata: ${JSON.stringify({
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
                content: "恢复成功",
                refs: [],
                created_at: "t",
              },
            })}\n\n`,
          ]);
        },
        reconnectDelaysMs: [0, 0],
        sleepImpl: async () => {},
      },
    ),
  );
  const expectedCursorUrl = `/api/sessions/sess-1/runs/${RUN_A}/events?cursor=${encodeURIComponent(`${RUN_A}:2`)}`;
  assert.equal(callsA.length, 3);
  assert.equal(callsA[0].method, "POST");
  assert.equal(callsA[1].url, expectedCursorUrl);
  assert.equal(callsA[2].url, expectedCursorUrl);
  assert.equal(callsA[2].headers["Last-Event-ID"], `${RUN_A}:2`);
  assert.equal(eventsA.filter((e) => e.type === "stream_disconnected").length, 2);
  assert.equal(eventsA.filter((e) => e.type === "stream_reconnected").length, 1);
  assert.equal(eventsA.at(-1)?.type, "done");

  // 场景 B：收到 root failed trace 后连接异常断开且首次 GET 抛错，必须继续重试拿到真实 error 而非提前 EOF
  let callsB = 0;
  const eventsB = await Array.fromAsync(
    runResumableTurn(
      "sess-1",
      { content: "问", mode: "agent", scope: "project", resumable: true, trace: true },
      {
        fetchImpl: async () => {
          callsB += 1;
          if (callsB === 1) {
            return sseResponse(
              [
                `id: ${RUN_A}:1\ndata: ${JSON.stringify({
                  type: "trace",
                  run: makeRun({ status: "failed", reason: "provider_unavailable" }),
                  node: makeNode({ kind: "run", status: "failed", reason: "provider_unavailable" }),
                })}\n\n`,
              ],
              { errorAfter: true },
            );
          }
          if (callsB === 2) {
            throw new TypeError("temporary disconnect");
          }
          return sseResponse([
            `id: ${RUN_A}:2\ndata: ${JSON.stringify({ type: "error", message: "回答未完成，请重试" })}\n\n`,
          ]);
        },
        reconnectDelaysMs: [0, 0],
        sleepImpl: async () => {},
      },
    ),
  );
  assert.equal(callsB, 3);
  assert.equal(eventsB.at(-1)?.type, "error");
});

test("#23 已处理审批不回退游标且不重发，跳号解决后再断线按新游标续接", async () => {
  // 场景 A：断线前审批已解决，重连应从最新游标 #4 续接，即使服务端误重放旧审批也不重发
  const callsA = [];
  const eventsA = await Array.fromAsync(
    runResumableTurn(
      "sess-1",
      {
        content: "修改批注",
        mode: "agent",
        scope: "file",
        file_id: "f1",
        resumable: true,
        trace: true,
      },
      {
        fetchImpl: async (url, init) => {
          callsA.push({ url, method: init?.method ?? "GET" });
          if (callsA.length === 1) {
            return sseResponse(
              [
                `id: ${RUN_A}:1\ndata: ${JSON.stringify({ type: "trace", run: makeRun(), node: makeNode() })}\n\n`,
                `id: ${RUN_A}:2\ndata: ${JSON.stringify({
                  type: "approval_required",
                  approval_id: APR_ID,
                  call_id: "call_1",
                  tool: "run_python",
                  arguments: { code: "print(1)" },
                  reason: "核对代码",
                })}\n\n`,
                `id: ${RUN_A}:3\ndata: ${JSON.stringify({
                  type: "approval_resolved",
                  approval_id: APR_ID,
                  call_id: "call_1",
                  tool: "run_python",
                  approved: true,
                })}\n\n`,
                `id: ${RUN_A}:4\ndata: ${JSON.stringify({
                  type: "tool_result",
                  call_id: "call_1",
                  name: "run_python",
                  ok: true,
                  summary: "完成",
                })}\n\n`,
              ],
              { errorAfter: true },
            );
          }
          return sseResponse([
            `id: ${RUN_A}:2\ndata: ${JSON.stringify({
              type: "approval_required",
              approval_id: APR_ID,
              call_id: "call_1",
              tool: "run_python",
              arguments: { code: "print(1)" },
              reason: "核对代码",
            })}\n\n`,
            `id: ${RUN_A}:5\ndata: ${JSON.stringify({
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
                content: "修改批注",
                refs: [],
                created_at: "t",
              },
              assistant: {
                id: "a1",
                session_id: "sess-1",
                role: "assistant",
                content: "已完成",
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
  assert.equal(
    callsA[1].url,
    `/api/sessions/sess-1/runs/${RUN_A}/events?cursor=${encodeURIComponent(`${RUN_A}:4`)}`,
  );
  assert.equal(eventsA.filter((e) => e.type === "approval_required").length, 1);
  assert.equal(eventsA.filter((e) => e.type === "approval_reverified").length, 0);
  assert.equal(eventsA.at(-1)?.type, "done");

  // 场景 B：首次断线回退 #1 后服务端跳过 #2 直接给 #3 approval_resolved 又断线，第二次重连应从 #3 续接
  const callsB = [];
  const eventsB = await Array.fromAsync(
    runResumableTurn(
      "sess-1",
      {
        content: "修改批注",
        mode: "agent",
        scope: "file",
        file_id: "f1",
        resumable: true,
        trace: true,
      },
      {
        fetchImpl: async (url, init) => {
          callsB.push({ url, method: init?.method ?? "GET" });
          if (callsB.length === 1) {
            return sseResponse(
              [
                `id: ${RUN_A}:1\ndata: ${JSON.stringify({ type: "trace", run: makeRun(), node: makeNode() })}\n\n`,
                `id: ${RUN_A}:2\ndata: ${JSON.stringify({
                  type: "approval_required",
                  approval_id: APR_ID,
                  call_id: "call_1",
                  tool: "run_python",
                  arguments: { code: "print(1)" },
                  reason: "核对代码",
                })}\n\n`,
              ],
              { errorAfter: true },
            );
          }
          if (callsB.length === 2) {
            return sseResponse(
              [
                `id: ${RUN_A}:3\ndata: ${JSON.stringify({
                  type: "approval_resolved",
                  approval_id: APR_ID,
                  call_id: "call_1",
                  tool: "run_python",
                  approved: true,
                })}\n\n`,
              ],
              { errorAfter: true },
            );
          }
          return sseResponse([
            `id: ${RUN_A}:4\ndata: ${JSON.stringify({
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
                content: "修改批注",
                refs: [],
                created_at: "t",
              },
              assistant: {
                id: "a1",
                session_id: "sess-1",
                role: "assistant",
                content: "继续完成",
                refs: [],
                created_at: "t",
              },
            })}\n\n`,
          ]);
        },
        reconnectDelaysMs: [0, 0],
        sleepImpl: async () => {},
      },
    ),
  );
  assert.equal(
    callsB[1].url,
    `/api/sessions/sess-1/runs/${RUN_A}/events?cursor=${encodeURIComponent(`${RUN_A}:1`)}`,
  );
  assert.equal(
    callsB[2].url,
    `/api/sessions/sess-1/runs/${RUN_A}/events?cursor=${encodeURIComponent(`${RUN_A}:3`)}`,
  );
  assert.equal(eventsB.filter((e) => e.type === "approval_reverified").length, 0);
  assert.equal(eventsB.at(-1)?.type, "done");
});

test("#23 不可信 stream_invalid 与 4xx 错误绝不回显上游原文，优先客户端枚举映射", async () => {
  // 已知 reason：忽略上游 message，使用客户端枚举文案
  const eventsKnown = await Array.fromAsync(
    runResumableTurn(
      "sess-1",
      { content: "问", mode: "agent", scope: "project", resumable: true, trace: true },
      {
        fetchImpl: async () =>
          sseResponse([
            `event: stream_invalid\ndata: ${JSON.stringify({
              type: "stream_invalid",
              run_id: RUN_A,
              reason: "approval_expired",
              status: "running",
              node: "approval",
              message: "RAW_UPSTREAM_SECRET_TRACE",
            })}\n\n`,
          ]),
      },
    ),
  );
  const knownInv = eventsKnown.at(-1);
  assert.equal(knownInv?.type, "stream_invalid");
  assert.equal(knownInv?.message, describeStreamInvalidReason("approval_expired", "running"));
  assert.doesNotMatch(knownInv?.message ?? "", /RAW_UPSTREAM_SECRET_TRACE/);

  // 未知 reason：也不回显上游 message，退回客户端安全默认文案
  const eventsUnknown = await Array.fromAsync(
    runResumableTurn(
      "sess-1",
      { content: "问", mode: "agent", scope: "project", resumable: true, trace: true },
      {
        fetchImpl: async () =>
          sseResponse([
            `event: stream_invalid\ndata: ${JSON.stringify({
              type: "stream_invalid",
              run_id: RUN_A,
              reason: "unexpected_internal_code",
              status: "unknown",
              node: null,
              message: "postgresql://secret@internal:5432/db",
            })}\n\n`,
          ]),
      },
    ),
  );
  const unknownInv = eventsUnknown.at(-1);
  assert.equal(unknownInv?.type, "stream_invalid");
  assert.equal(
    unknownInv?.message,
    describeStreamInvalidReason("unexpected_internal_code", "unknown"),
  );
  assert.doesNotMatch(unknownInv?.message ?? "", /postgresql|secret/);

  // 非重试 4xx：也不透传响应体原文
  let count = 0;
  const eventsHttp = await Array.fromAsync(
    runResumableTurn(
      "sess-1",
      { content: "问", mode: "agent", scope: "project", resumable: true, trace: true },
      {
        fetchImpl: async () => {
          count += 1;
          if (count === 1) {
            return sseResponse(
              [
                `id: ${RUN_A}:1\ndata: ${JSON.stringify({ type: "trace", run: makeRun(), node: makeNode() })}\n\n`,
              ],
              { errorAfter: true },
            );
          }
          return new Response(JSON.stringify({ message: "RAW_BACKEND_404_DETAIL" }), {
            status: 404,
          });
        },
        reconnectDelaysMs: [0],
        sleepImpl: async () => {},
      },
    ),
  );
  const httpInv = eventsHttp.at(-1);
  assert.equal(httpInv?.type, "stream_invalid");
  assert.equal(httpInv?.reason, "http_error");
  assert.equal(httpInv?.message, describeStreamInvalidReason("http_error", "running"));
  assert.doesNotMatch(httpInv?.message ?? "", /RAW_BACKEND_404_DETAIL/);
});
