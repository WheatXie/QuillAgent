import assert from "node:assert/strict";
import test from "node:test";
import { api } from "../src/api.ts";
import { runUsage, tokenLabel, usageLabel } from "../src/shell/runUsage.ts";
import {
  attention,
  diagnostic,
  elapsed,
  explainStatus,
  laneOrder,
  localSnapshot,
  mergeTrace,
  observedSteps,
  recordedSteps,
  runHistory,
  teamTiming,
} from "../src/shell/runTrace.ts";
import {
  applyPublicToolEvent,
  buildTimelineSteps,
  canDeleteTimelineRun,
  deriveTimelineSummary,
  formatLocationBadges,
  formatSanitizedCopySummary,
  isHistoricalReadOnly,
  isSameTimelineTarget,
  matchArchivedRun,
  resolveLatestTimelineTarget,
  sanitizeLocations,
  sanitizePublicText,
  settlePublicToolCalls,
  shortDuration,
  timelineTargetKey,
} from "../src/shell/timelineModel.ts";

const base = Date.parse("2026-01-05T08:00:00.000Z");
const time = (offset) => new Date(base + offset).toISOString();
const run = {
  run_id: "secret-run",
  session_id: "secret-session",
  assistant_id: null,
  mode: "agent",
  status: "running",
  started_at: time(0),
  ended_at: null,
  duration_ms: 0,
  reason: null,
  truncated: false,
};
function node(id, kind, start, duration, parent = run.run_id, more = {}) {
  return {
    node_id: id,
    parent_id: parent,
    name: kind,
    kind,
    started_at: time(start),
    duration_ms: duration ?? 0,
    ended_at: duration == null ? null : time(start + duration),
    status: duration == null ? "running" : "completed",
    tokens: null,
    reason: null,
    ...more,
  };
}

test("行内命令、时间线与脱敏复制共用毫秒、秒和分秒格式", () => {
  assert.deepEqual([0, 12.6, 999, 1000, 1250, 59_999, 60_000, 125_999].map(shortDuration), [
    "0ms",
    "13ms",
    "999ms",
    "1.0s",
    "1.3s",
    "60.0s",
    "1m 0s",
    "2m 5s",
  ]);
});

test("增量按节点覆盖，终态不重复计时，下一轮不串节点", () => {
  const root = node(run.run_id, "run", 0, null, null);
  const first = mergeTrace(undefined, { run, node: root });
  const live = mergeTrace(first, { run, node: node("m", "model", 120) });
  const done = mergeTrace(live, { run, node: node("m", "model", 120, 515) });
  assert.equal(recordedSteps(live, base + 700)[0].duration, 580);
  assert.equal(recordedSteps(done, base + 700)[0].duration, 515);
  assert.equal(done.nodes.length, 2);
  assert.equal(first.nodes.length, 1);
  assert.equal(elapsed({ ...run, status: "failed", duration_ms: 923 }, base + 10000), 923);
  const next = mergeTrace(done, {
    run: { ...run, run_id: "next" },
    node: node("next", "run", 5000),
  });
  assert.deepEqual(
    next.nodes.map((n) => n.node_id),
    ["next"],
  );
});

test("交错的并发步骤按分支归位，用时保留重叠，最近失败优先落到子步骤", () => {
  const nodes = [
    node("a", "agent", 100, 700, run.run_id, { name: "evidence_scout", status: "failed" }),
    node("b", "agent", 110, 400, run.run_id, { name: "claim_reviewer" }),
    node("bm", "model", 111, 250, "b"),
    node("am", "model", 115, 300, "a"),
    node("bt", "tool", 372, 100, "b", { name: "search_project" }),
    node("at", "tool", 420, 360, "am", {
      name: "read_file",
      status: "failed",
      reason: "tool_error",
    }),
  ];
  const steps = recordedSteps({ ...run, nodes }, base + 900);
  assert.deepEqual(
    laneOrder(steps).map((step) => step.id),
    ["a", "am", "at", "b", "bm", "bt"],
  );
  assert.deepEqual(steps.at(-1).parents, ["a", "am"]);
  assert.equal(attention(steps).failed.id, "at");
  assert.equal(attention(steps).longest.id, "at");
  assert.deepEqual(teamTiming(steps), { elapsed: 700, combined: 1100 });
  assert.equal(teamTiming(steps.slice(1)), undefined);
});

test("审批等待、拒绝、断线、用户停止分开，等待优先显示", () => {
  const nodes = [
    node("confirm", "approval", 300, null, run.run_id, { name: "run_python" }),
    node("retry", "model", 500),
  ];
  const live = recordedSteps({ ...run, nodes }, base + 1000);
  assert.equal(attention(live).active.id, "confirm");
  assert.equal(live[0].duration, 700);
  const halted = live.map((step, index) => ({
    ...step,
    status: index ? "disconnected" : "rejected",
  }));
  assert.equal(attention(halted).failed, undefined);
  assert.equal(attention(halted).stopped.id, "retry");
  assert.match(explainStatus("paused", "cancelled"), /用户停止/);
  assert.match(explainStatus("paused", "disconnected"), /连接中断/);
});

test("在途导出按当前时刻计算，优先定位等待最久的分支末端", () => {
  const detail = {
    ...run,
    nodes: [
      node(run.run_id, "run", 0, null, null),
      node("secret-agent", "agent", 100),
      node("secret-old", "model", 200, null, "secret-agent"),
      node("secret-new", "model", 4900),
    ],
  };
  const steps = recordedSteps(detail, base + 5100);
  assert.equal(attention(steps).active.id, "secret-old");
  const clean = diagnostic(detail, base + 5100);
  assert.equal(clean.focus.active, 3);
  assert.equal(clean.steps[2].duration_ms, 4900);
  assert.equal(clean.duration_ms, 5100);
  assert.doesNotMatch(JSON.stringify(clean), /secret|2026-/);
});

test("整轮结束后悬空步骤标成中断，旧快照不继续计时或补成功", () => {
  const detail = { ...run, status: "completed", nodes: [node("old", "model", 10)] };
  const steps = recordedSteps(detail, base + 70000);
  assert.equal(attention(steps).active, undefined);
  assert.equal(attention(steps).stopped.reason, "missing_end");
  const clean = diagnostic(detail, base + 70000);
  assert.equal(clean.steps[0].status, "interrupted");
  assert.equal(clean.steps[0].duration_ms, 0);
  assert.equal(clean.focus.stopped, 1);
});

test("历史问题筛选保留正在运行的项目，区分用户停止与断线暂停", () => {
  const interrupted = { ...run, status: "interrupted", reason: "restart" };
  const paused = { ...run, status: "paused", reason: "disconnected" };
  const cancelled = { ...run, status: "paused", reason: "cancelled" };
  const rows = [run, interrupted, cancelled, paused];
  const activeFilter = runHistory(rows, true);
  assert.deepEqual(activeFilter.current, [run]);
  assert.deepEqual(activeFilter.filtered, [interrupted, paused]);
  assert.equal(activeFilter.issueCount, 2);
  assert.equal(runHistory(rows, false).filtered.length, 3);
  assert.deepEqual(runHistory([cancelled], true).filtered, [cancelled]);
});

test("服务不可达时冻结最后一帧，停止意图不能冒充服务器回执", () => {
  const before = {
    ...run,
    duration_ms: 4200,
    nodes: [node("secret-read", "retrieval", 0, 600), node("secret-model", "model", 700)],
  };
  const snapshot = localSnapshot(before, false);
  const saved = diagnostic(snapshot, base + 900000);
  assert.equal(saved.duration_ms, 4200);
  assert.equal(saved.steps[0].status, "completed");
  assert.equal(saved.steps[1].duration_ms, 3500);
  assert.equal(saved.steps[1].reason, "local_snapshot");
  assert.equal(saved.focus.stopped, 2);
  assert.doesNotMatch(JSON.stringify(saved), /secret|2026-/);
  assert.equal(localSnapshot(before, true).reason, "stop_unconfirmed");
  assert.equal(before.nodes[1].status, "running");
});

test("旧工具事件保留实测毫秒，缺失的时刻和耗时不补零", () => {
  const steps = observedSteps(
    [
      { id: "x", tool: { name: "精读段落" }, status: "success" },
      { id: "y", tool: { name: "工具" }, status: "error", durationMs: 17 },
      { id: "z", tool: { name: "工具" }, status: "approval", observedAt: base + 50 },
    ],
    base + 300,
  );
  assert.deepEqual(
    steps.map((step) => step.start),
    [null, null, null],
  );
  assert.deepEqual(
    steps.map((step) => step.duration),
    [null, 17, 250],
  );
  assert.equal(attention(steps).active.kind, "approval");
  assert.equal(attention(steps).failed.id, "y");
});

test("脱敏诊断不包含标识符、绝对时间、参数、问题、输出或未知错误原文", () => {
  const detail = {
    ...run,
    assistant_id: "secret-answer",
    prompt: "secret-question",
    nodes: [
      node(run.run_id, "run", 0, 660, null),
      node("secret-m", "model", 70, 390, run.run_id, { tokens: 681 }),
      node("secret-t", "tool", 460, 160, "secret-m", {
        name: "secret-name",
        arguments: "secret-input",
        output: "secret-output",
        status: "failed",
        reason: "secret-stack",
      }),
    ],
  };
  const clean = diagnostic(detail);
  assert.doesNotMatch(JSON.stringify(clean), /secret|2026-|assistant_id|session_id/);
  assert.equal(clean.steps[2].parent, 2);
  assert.equal(clean.steps[2].start_ms, 460);
  assert.equal(clean.steps[1].tokens, 681);
});

test("核验详情跟踪两支提供的编号，导出不保留未知字段或上游文本", () => {
  const citations = {
    registered: 2,
    cited: 1,
    inline: 1,
    unknown: 0,
    retained: 1,
    locators: 1,
    evidence_scout: [1, 2],
    claim_reviewer: [2, "secret"],
    team_retained: [2, 777],
    answer: "secret-answer",
  };
  const detail = { ...run, nodes: [node("v", "verification", 5, 2, run.run_id, { citations })] };
  const [row] = recordedSteps(detail, null);
  assert.match(row.citationSummary, /找依据 E1、E2 · 查局限 E2 · 采纳助手证据 E2/);
  assert.equal(row.quantitySummary, undefined);
  const exported = diagnostic(detail);
  assert.doesNotMatch(JSON.stringify(exported), /secret|777/);
  assert.equal(exported.steps[0].citations.retained, 1);
  assert.match(explainStatus("failed", "empty_answer"), /未返回正文/);
  assert.match(explainStatus("skipped", "insufficient_evidence"), /证据不足/);
  assert.match(explainStatus("failed", "unknown_citation"), /未登记/);
  assert.match(explainStatus("failed", "missing_citation"), /未引用/);
});

test("逐句核对只进入研究核验详情和脱敏摘要，不能改变状态或显示实际数值", () => {
  function fixture(quantities, mode = "agent", status = "completed") {
    const citations = {
      registered: 3,
      cited: 2,
      inline: 2,
      unknown: 0,
      retained: 2,
      locators: 2,
      quantities,
    };
    const v = node("v", "verification", 5, 2, run.run_id, { citations, status });
    return { ...run, mode, nodes: [v] };
  }
  const raw = { checked: 3, missing: 1, sources: [3], quote: "secret", value: 7719.364 };
  const detail = fixture(raw);
  const [step] = recordedSteps(detail, null);
  assert.equal(step.status, "completed");
  assert.match(step.quantitySummary, /核对 3 个数值.*未找到 1 个.*E3.*不能证明说法正确/);
  const clean = diagnostic(detail);
  assert.deepEqual(clean.steps[0].citations.quantities, { checked: 3, missing: 1, sources: [3] });
  assert.doesNotMatch(JSON.stringify([step, clean]), /secret|7719/);
  const hit = fixture({ ...raw, missing: 0 });
  assert.match(recordedSteps(hit, null)[0].quantitySummary, /均在所引摘录中找到/);
  assert.deepEqual(diagnostic(hit).steps[0].citations.quantities.sources, []);
  const badIds = fixture({ ...raw, sources: [1, "secret", 4444] });
  assert.deepEqual(diagnostic(badIds).steps[0].citations.quantities.sources, []);
  for (const other of [
    fixture(raw, "chat"),
    fixture(raw, "rag"),
    fixture(raw, "agent", "failed"),
    fixture({ ...raw, missing: 4 }),
    fixture({ ...raw, checked: 777 }),
    fixture({ ...raw, checked: true }),
  ]) {
    assert.equal(recordedSteps(other, null)[0].quantitySummary, undefined);
    assert.equal(diagnostic(other).steps[0].citations.quantities, undefined);
  }
});

test("旧 SSE、新增 trace 和工具事件混合分片可读，只有显式协作才扩展请求", async (t) => {
  const events = [
    { type: "trace", run, node: node("m", "model", 0) },
    { type: "tool_call", name: "search_project", call_id: "call", arguments: {} },
    { type: "tool_result", name: "search_project", call_id: "call", ok: true, summary: "有结果" },
    { type: "text", delta: "已核验" },
  ];
  const requests = [];
  t.mock.method(globalThis, "fetch", async (path, init) => {
    requests.push({ path, body: JSON.parse(init.body) });
    const rows = path.includes("?trace=true") ? events : events.slice(1);
    const data = new TextEncoder().encode(
      rows.map((event) => "data: " + JSON.stringify(event) + "\n\n").join(""),
    );
    return new Response(
      new ReadableStream({
        start(controller) {
          for (let i = 0; i < data.length; i += 7) controller.enqueue(data.slice(i, i + 7));
          controller.close();
        },
      }),
    );
  });
  const agent = { mode: "agent", content: "问题" };
  assert.deepEqual(await Array.fromAsync(api.streamTurn("sid", agent)), events.slice(1));
  assert.deepEqual(
    await Array.fromAsync(api.streamTurn("sid", { ...agent, trace: true, team: true })),
    events,
  );
  await Array.fromAsync(api.streamTurn("sid", { ...agent, team: true, resume_id: "p" }));
  await Array.fromAsync(api.streamTurn("sid", { ...agent, team: true, mode: "rag" }));
  assert.deepEqual(requests[0], { path: "/api/sessions/sid/turns/stream", body: agent });
  assert.deepEqual(requests[1], {
    path: "/api/sessions/sid/turns/stream?trace=true",
    body: { ...agent, team: true, team_policy: "dynamic" },
  });
  assert.equal("team" in requests[2].body, false);
  assert.equal("team" in requests[3].body, false);
  for (const { body } of requests.slice(2)) assert.equal("team_policy" in body, false);
});

test("两支助手四次加主流程一次，父节点、回执和重复事件不重复计费", () => {
  const model = (id, parent) => node(id, "model", 20, 50, parent, { tokens: 285 });
  const nodes = [
    node(run.run_id, "run", 0, 600, null, { tokens: 1425 }),
    node("a", "agent", 0, 310, run.run_id, { tokens: 570 }),
    node("b", "agent", 0, 311, run.run_id, { tokens: 570 }),
    model("a1", "a"),
    model("b1", "b"),
    node("tool", "tool", 50, 10, "a", { tokens: 99 }),
    model("b2", "b"),
    model("a2", "a"),
    node("m", "model", 300),
    model("m"),
    model("m"),
    node("skip", "model", 550, 0, run.run_id, { status: "skipped" }),
  ];
  const usage = runUsage({ ...run, status: "completed", nodes });
  assert.equal(usage.total.calls, 5);
  assert.equal(usage.total.tokens, 1425);
  assert.equal(usage.helpers.calls, 4);
  assert.equal(usage.helpers.tokens, 1140);
  assert.equal(usage.main.calls, 1);
  assert.equal(usage.main.tokens, 285);
  assert.match(usageLabel(usage, false), /^本次 5 次模型调用 · 1,425\stokens$/);
});

test("记忆筛选与改写属于主流程，沿父链区分助手，不对丢失或循环的归属做猜测", () => {
  const nodes = [
    node("p", "prepare", 0, 100),
    node("history", "model", 1, 98, "p", { name: "history", tokens: 11 }),
    node("r", "model", 100, 20, run.run_id, { name: "rewrite", tokens: 22 }),
    node("a", "agent", 120, 200),
    node("sub", "tool", 130, 20, "a"),
    node("submodel", "model", 131, 10, "sub", { tokens: 17 }),
    node("no-parent", "model", 340, 35, "missing", { tokens: 9 }),
    node("cycle", "model", 390, 24, "cycle", { tokens: 3 }),
  ];
  const usage = runUsage({ ...run, nodes, truncated: true });
  assert.equal(usage.total.tokens, 62);
  assert.equal(usage.main.tokens, 33);
  assert.equal(usage.history.tokens, 11);
  assert.equal(usage.rewrite.tokens, 22);
  assert.equal(usage.helpers.tokens, 17);
  assert.equal(usage.unknown.tokens, 12);
  assert.match(usageLabel(usage, false), /仅记录 5 次/);
});

test("在途、失败、缺少用量及明确零值分开，重试和接续只统计自己的 model 节点", () => {
  const first = node("m", "model", 0);
  const live = mergeTrace(undefined, { run, node: first });
  assert.equal(tokenLabel(runUsage(live).total), "等待用量");
  const failed = mergeTrace(live, { run, node: { ...first, status: "failed" } });
  assert.equal(runUsage(failed).total.tokens, null);
  assert.equal(tokenLabel(runUsage(failed).total), "用量未返回");
  const next = node("n", "model", 50, 12, run.run_id, { tokens: 80 });
  const mixed = mergeTrace(failed, { run, node: next });
  assert.equal(runUsage(mixed).total.reported, 1);
  assert.match(usageLabel(runUsage(mixed), false), /2 次模型调用 · 已返回 80/);
  assert.match(usageLabel(runUsage(localSnapshot(mixed, false)), false), /仅记录/);
  const resumed = mergeTrace(mixed, {
    run: { ...run, run_id: "resume", status: "completed" },
    node: node("n", "model", 0, 30, "resume", { tokens: 0 }),
  });
  assert.match(usageLabel(runUsage(resumed), true), /^本次接续 1 次模型调用 · 0\stokens$/);
  for (const tokens of [NaN, -1, "20", 0.5, 10 ** 10 + 1]) {
    assert.equal(runUsage({ ...run, nodes: [{ ...next, tokens }] }).total.tokens, null);
  }
  assert.equal(runUsage({ ...run, nodes: [node("tool", "tool", 0, 20)] }), undefined);
});

test("历史记录只读与清除门禁：进行中不可删，归档终态只读可清除且不影响其他会话", () => {
  assert.equal(isHistoricalReadOnly({ live: true, status: "running" }), false);
  assert.equal(isHistoricalReadOnly({ live: false, status: "completed" }), true);
  assert.equal(isHistoricalReadOnly({ live: false, status: "interrupted" }), true);
  assert.equal(isHistoricalReadOnly({ live: true, status: "cancelled" }), true);

  const settled = { ...run, status: "completed" };
  assert.equal(canDeleteTimelineRun({ hasArchive: true, live: false, run: settled }), true);
  assert.equal(canDeleteTimelineRun({ hasArchive: true, live: true, run }), false);
  assert.equal(canDeleteTimelineRun({ hasArchive: true, live: false, run }), false);
  assert.equal(canDeleteTimelineRun({ hasArchive: false, live: false, run: settled }), false);
});

test("打开哪个 run、单实例去重、会话隔离与同问重试不串轮", () => {
  const s1Old = {
    ...run,
    session_id: "sess-1",
    run_id: "run-old",
    assistant_id: "asst-1",
    status: "completed",
    started_at: time(0),
  };
  const s1Unanswered = {
    ...run,
    session_id: "sess-1",
    run_id: "run-unanswered",
    assistant_id: null,
    status: "interrupted",
    reason: "restart",
    started_at: time(5000),
  };
  const s2Other = {
    ...run,
    session_id: "sess-2",
    run_id: "run-other",
    assistant_id: "asst-1",
    status: "completed",
    started_at: time(9000),
  };

  // 会话严格隔离：sess-1 不匹配 sess-2 的归档
  assert.equal(
    matchArchivedRun([s2Other], { sessionId: "sess-1", assistantId: "asst-1" }),
    undefined,
  );
  assert.equal(
    matchArchivedRun([s1Old, s2Other], { sessionId: "sess-1", assistantId: "asst-1" })?.run_id,
    "run-old",
  );

  // /timeline 优先打开在途轮；无在途时打开最近有轨迹的回答；仅有无答复归档时也能打开
  const livePick = resolveLatestTimelineTarget({
    sessionId: "sess-1",
    turns: [
      { turnId: "t1", versionId: "v1", assistantId: "asst-1", live: false, hasData: true },
      { turnId: "t2", versionId: "v2", runId: "run-live", live: true, hasData: true },
    ],
    archiveRows: [s1Old, s1Unanswered, s2Other],
  });
  assert.equal(livePick?.key, "run:run-live");
  assert.equal(livePick?.source, "slash");

  const unansweredPick = resolveLatestTimelineTarget({
    sessionId: "sess-1",
    turns: [],
    archiveRows: [s1Unanswered, s2Other],
  });
  assert.equal(unansweredPick?.runId, "run-unanswered");
  assert.equal(unansweredPick?.sessionId, "sess-1");

  // 空会话无记录返回 null，绝不越界打开其他会话
  assert.equal(
    resolveLatestTimelineTarget({
      sessionId: "sess-empty",
      turns: [],
      archiveRows: [s1Old, s2Other],
    }),
    null,
  );

  // 同轮先按 turn/version 打开、随后到达 run_id，判定为同一实例，不开双窗
  const beforeRunId = {
    sessionId: "sess-1",
    key: timelineTargetKey({ turnId: "t2", versionId: "v1" }),
    turnId: "t2",
    versionId: "v1",
    source: "inline",
  };
  const afterRunId = {
    sessionId: "sess-1",
    key: timelineTargetKey({ runId: "run-live", turnId: "t2", versionId: "v1" }),
    runId: "run-live",
    turnId: "t2",
    versionId: "v1",
    source: "slash",
  };
  assert.equal(isSameTimelineTarget(beforeRunId, afterRunId), true);

  // 重试同一提问产生新 versionId，与旧版区分不串轮
  const retried = {
    sessionId: "sess-1",
    key: timelineTargetKey({ turnId: "t2", versionId: "v2" }),
    turnId: "t2",
    versionId: "v2",
    source: "inline",
  };
  assert.equal(isSameTimelineTarget(beforeRunId, retried), false);
  assert.equal(isSameTimelineTarget(beforeRunId, { ...beforeRunId, sessionId: "sess-2" }), false);
});

test("事件聚合去重、审批确认不等于已写入（以 tool_result.ok 为准）及 #17 工具支持", () => {
  // 1) 同 call_id 去重，并按 read_annotations / propose_studio 正确展示
  let calls = applyPublicToolEvent(
    [],
    {
      type: "tool_call",
      call_id: "call_1",
      name: "read_annotations",
      arguments: { secret_arg: "hidden" },
      summary: "进行中：读取活动文件的标记",
    },
    base,
  );
  calls = applyPublicToolEvent(
    calls,
    {
      type: "tool_call",
      call_id: "call_1",
      name: "read_annotations",
      arguments: {},
      summary: "进行中：读取活动文件的标记",
    },
    base + 20,
  );
  assert.equal(calls.length, 1);
  assert.equal(calls[0].label, "读取文件标记");

  calls = applyPublicToolEvent(
    calls,
    {
      type: "tool_result",
      call_id: "call_1",
      name: "read_annotations",
      ok: true,
      summary: "已完成：读取活动文件的标记",
      duration_ms: 42,
    },
    base + 50,
  );
  assert.equal(calls[0].status, "success");
  assert.equal(calls[0].resultOk, true);
  assert.equal(calls[0].durationMs, 42);

  // 2) propose_studio 经 approval_resolved(approved=true) 后尚未拿到 tool_result，绝不写成已写入
  calls = applyPublicToolEvent(
    calls,
    {
      type: "approval_required",
      call_id: "call_2",
      approval_id: "apr_0123456789abcdef0123456789abcdef",
      tool: "propose_studio",
      arguments: { code: "secret-payload" },
      preview: { raw_image: "data:image/png;base64,AAAA" },
      reason: "请核对 2 项改动",
    },
    base + 100,
  );
  assert.equal(calls.length, 2);
  assert.equal(calls[1].status, "approval");
  const live = { live: true, stopped: false };
  assert.equal(deriveTimelineSummary({ ...live, calls }).statusLabel, "等待确认");

  calls = applyPublicToolEvent(
    calls,
    {
      type: "approval_resolved",
      call_id: "call_2",
      approval_id: "apr_0123456789abcdef0123456789abcdef",
      tool: "propose_studio",
      approved: true,
    },
    base + 200,
  );
  assert.equal(calls[1].status, "approved_pending");
  assert.deepEqual(deriveTimelineSummary({ ...live, calls }), {
    statusLabel: "已批准",
    tone: "running",
    headline: "预演 PDF 改动 · 等待执行结果",
  });
  assert.equal(calls[1].resultOk, undefined);
  assert.doesNotMatch(calls[1].summary ?? "", /已写入|已完成/);

  // 3) 纠偏撤销导致 approved=true 后 tool_result.ok=false：严格标为失败/未执行
  const revoked = applyPublicToolEvent(
    calls,
    {
      type: "tool_result",
      call_id: "call_2",
      name: "propose_studio",
      ok: false,
      error: "approval_revoked",
      summary: "审批已撤销，未执行",
    },
    base + 260,
  );
  assert.equal(revoked[1].status, "error");
  const ended = { live: false, stopped: false, calls: revoked };
  assert.equal(deriveTimelineSummary(ended).statusLabel, "失败");
  assert.equal(deriveTimelineSummary({ ...ended, stopped: true }).statusLabel, "已停止");
  assert.equal(
    deriveTimelineSummary({ ...ended, run: { ...run, status: "completed" } }).statusLabel,
    "已完成",
  );
  assert.equal(revoked[1].resultOk, false);
  const revokedSteps = buildTimelineSteps({
    traceSteps: [],
    calls: revoked,
    now: null,
    live: false,
  });
  assert.match(revokedSteps[1].approvalNote ?? "", /未成功执行/);

  // 4) 批准后在 tool_result 到达前停止：绝不伪造已写入
  const halted = settlePublicToolCalls(calls, "stopped");
  assert.equal(halted[1].status, "stopped");
  assert.equal(halted[1].resultOk, false);
  assert.match(halted[1].summary ?? "", /未收到执行结果/);

  // 5) 只有收到 tool_result.ok === true 才确认采纳成功
  const written = applyPublicToolEvent(
    calls,
    {
      type: "tool_result",
      call_id: "call_2",
      name: "propose_studio",
      ok: true,
      summary: "已采纳预演，原 PDF 保持不变",
      duration_ms: 85,
    },
    base + 300,
  );
  assert.equal(written[1].status, "success");
  assert.equal(written[1].resultOk, true);
  assert.equal(written[1].summary, "已采纳预演，原 PDF 保持不变");
});

test("脱敏边界与未知事件回退：reasoning、参数、凭据、图像载荷与未知事件不进入界面和摘要", () => {
  // 阻断凭据、图像 base64、原始 JSON
  assert.equal(sanitizePublicText("Bearer secret-token-123"), undefined);
  assert.equal(sanitizePublicText("api_key=sk-1234567890abcdef"), undefined);
  assert.equal(sanitizePublicText("data:image/png;base64,iVBORw0KGgo="), undefined);
  assert.equal(sanitizePublicText('{"code":"print(1)"}'), undefined);
  assert.equal(sanitizePublicText("已完成：检索文献，共 2 条"), "已完成：检索文献，共 2 条");

  // 受控位置只保留白名单字段，剔除原文 snippet/path 与非法编号
  const locs = sanitizeLocations(
    [
      {
        evidence_id: "e1",
        file_id: "abcdef123456",
        page: 3,
        line_start: 1,
        line_end: 3,
        snippet: "secret-paper-text",
        path: "/Users/secret.pdf",
      },
      { evidence_id: "BAD", file_id: "abcdef123456", page: 1 },
      { evidence_id: "E2", file_id: "invalid-id", page: 2 },
    ],
    ["E1", "E2"],
  );
  assert.deepEqual(locs, [
    { evidence_id: "E1", file_id: "abcdef123456", page: 3, line_start: 1, line_end: 3 },
  ]);
  assert.deepEqual(formatLocationBadges(locs, ["E1"]), ["E1 · 第 3 页 · 第 2–4 行"]);

  // reasoning 与未来未知事件安全忽略
  const initial = applyPublicToolEvent(
    [],
    {
      type: "tool_call",
      call_id: "c1",
      name: "search_project",
      arguments: { query: "secret-query", token: "sk-1234567890" },
      summary: "进行中：检索文献，定位候选证据",
    },
    base,
  );
  const afterReasoning = applyPublicToolEvent(initial, {
    type: "reasoning",
    delta: "secret-chain-of-thought",
  });
  const afterUnknown = applyPublicToolEvent(afterReasoning, {
    type: "steering",
    payload: "secret-steering-raw",
  });
  const afterResult = applyPublicToolEvent(
    afterUnknown,
    {
      type: "tool_result",
      call_id: "c1",
      name: "search_project",
      ok: true,
      summary: "已完成：检索文献，共 1 条（E1）",
      output: "raw-full-text-secret",
      evidence_ids: ["E1"],
      locations: [
        { evidence_id: "E1", file_id: "abcdef123456", page: 4, snippet: "secret-snippet" },
      ],
      duration_ms: 120,
    },
    base + 120,
  );
  assert.doesNotMatch(
    JSON.stringify(afterResult),
    /secret-query|sk-123456|secret-chain-of-thought|raw-full-text-secret|secret-snippet/,
  );

  // 未知工具名、未知节点类型与未知状态安全回退
  const weirdDetail = {
    ...run,
    status: "completed",
    nodes: [
      node("u1", "future_kind", 10, 50, run.run_id, {
        name: "future_secret_tool",
        status: "future_status",
        reason: "secret_reason",
      }),
    ],
  };
  const weirdSteps = buildTimelineSteps({
    traceSteps: recordedSteps(weirdDetail, null),
    detail: weirdDetail,
    calls: afterResult,
    now: null,
    live: false,
  });
  assert.equal(weirdSteps[0].kind, "unknown");
  assert.equal(weirdSteps[0].status, "unknown");
  assert.equal(weirdSteps[0].statusLabel, "状态未知");
  assert.equal(weirdSteps[0].reason, null);
  assert.equal(explainStatus("future_status", "secret_reason"), "状态未知");

  // 回答内联摘要区分停止中与超时，复制摘要不含敏感信息
  const stoppingSummary = deriveTimelineSummary({
    run,
    steps: weirdSteps,
    calls: afterResult,
    live: false,
    stopped: true,
    stopping: true,
  });
  assert.equal(stoppingSummary.tone, "stopping");
  assert.equal(stoppingSummary.statusLabel, "停止中");
  const publicSteps = buildTimelineSteps({
    traceSteps: [],
    calls: afterResult,
    now: null,
    live: false,
  });
  assert.deepEqual(publicSteps[0].locationBadges, ["E1 · 第 4 页"]);

  const timeoutSummary = deriveTimelineSummary({
    run: { ...run, status: "interrupted", reason: "timeout" },
    steps: [],
    calls: [],
    live: false,
    stopped: false,
  });
  assert.equal(timeoutSummary.statusLabel, "已超时");

  const copied = formatSanitizedCopySummary({
    mode: "agent",
    statusLabel: "已完成",
    durationMs: 120,
    steps: publicSteps,
  });
  assert.match(copied, /研究过程 · 已完成 · 120ms/);
  assert.match(copied, /E1 · 第 4 页/);
  assert.doesNotMatch(copied, /secret|abcdef123456|2026-/);
});

test("#16 多工具回合浮窗摘要：保留工具顺序、相邻重复合并、过多折叠且不泄露原始载荷", () => {
  const detail = {
    ...run,
    status: "completed",
    duration_ms: 1850,
    nodes: [
      node(run.run_id, "run", 0, 1850, null),
      node("t1", "tool", 50, 80, run.run_id, { name: "list_files" }),
      node("t2", "tool", 140, 70, run.run_id, { name: "list_files" }),
      node("t3", "tool", 260, 220, run.run_id, { name: "search_project" }),
      node("t4", "tool", 520, 180, run.run_id, { name: "read_file" }),
      node("t5", "tool", 760, 110, run.run_id, { name: "read_annotations" }),
      node("t6", "tool", 980, 260, run.run_id, { name: "propose_studio" }),
    ],
  };
  const calls = [
    {
      id: "c1",
      name: "list_files",
      label: "查看目录",
      status: "success",
      summary: "已完成：列出项目文献，共 3 篇",
      resultOk: true,
      evidenceIds: [],
      locations: [],
    },
    {
      id: "c2",
      name: "list_files",
      label: "查看目录",
      status: "success",
      summary: "已完成：列出项目文献，共 3 篇",
      resultOk: true,
      evidenceIds: [],
      locations: [],
    },
    {
      id: "c3",
      name: "search_project",
      label: "检索文献",
      status: "success",
      summary: "已完成：检索文献，定位候选证据，共 2 条（E1、E2）",
      resultOk: true,
      evidenceIds: ["E1", "E2"],
      locations: [],
    },
    {
      id: "c4",
      name: "read_file",
      label: "精读段落",
      status: "success",
      summary: "已完成：阅读文献片段，核对原文，共 1 条（E1）",
      resultOk: true,
      evidenceIds: ["E1"],
      locations: [],
    },
    {
      id: "c5",
      name: "read_annotations",
      label: "读取文件标记",
      status: "success",
      summary: "已完成：读取活动文件的标记",
      resultOk: true,
      evidenceIds: [],
      locations: [],
    },
    {
      id: "c6",
      name: "propose_studio",
      label: "预演 PDF 改动",
      status: "success",
      summary: "已采纳预演，原 PDF 保持不变",
      resultOk: true,
      evidenceIds: [],
      locations: [],
    },
  ];
  const steps = buildTimelineSteps({
    traceSteps: recordedSteps(detail, null),
    detail,
    calls,
    now: null,
    live: false,
  });
  // 折叠只影响标题，浮窗仍展示全部步骤及回执。
  assert.deepEqual(
    steps.map((step) => step.summary),
    calls.map((call) => call.summary),
  );
  const summary = deriveTimelineSummary({
    run: detail,
    detail,
    steps,
    calls,
    live: false,
    stopped: false,
  });
  assert.equal(summary.headline, "查看目录 ×2 · 检索文献 · +2 项 · 预演 PDF 改动");
  assert.doesNotMatch(summary.headline, /共 \d+ 步/);

  // propose_studio 受控错误码文案完整覆盖
  assert.match(explainStatus("failed", "studio_conflict"), /版本已变化/);
  assert.match(explainStatus("failed", "studio_revoked"), /旧预演已撤销/);
  assert.match(explainStatus("failed", "studio_ambiguous"), /具体页码或标记/);
  assert.match(explainStatus("failed", "studio_unsafe"), /安全展示/);
  assert.match(explainStatus("failed", "studio_busy"), /正在编辑/);

  const headline = (calls) =>
    deriveTimelineSummary({ run: detail, steps: [], calls, live: false, stopped: false }).headline;
  // 旧记录没有工具节点时按公开调用回退，失败、非相邻及未知工具不能合并。
  assert.equal(headline(calls), summary.headline);
  assert.equal(headline([calls[0], calls[2], calls[0]]), "查看目录 · 检索文献 · 查看目录");
  assert.equal(headline([calls[0], { ...calls[1], status: "error" }]), "查看目录 · 查看目录");
  const unknown = { ...calls[0], name: "unknown", label: "secret-label" };
  assert.equal(headline([unknown, unknown]), "核验步骤 · 核验步骤");
});

test("浮窗与行内读取同一运行状态，流中审批、重连、停止和断线优先级一致", () => {
  const detail = {
    ...run,
    nodes: [node("a", "approval", 0, null, run.run_id, { name: "propose_studio" })],
  };
  const steps = buildTimelineSteps({
    traceSteps: recordedSteps(detail, null),
    detail,
    now: null,
    live: true,
  });
  const state = { detail, live: true, stopped: false };
  for (const [overrides, label] of [
    [{}, "等待确认"],
    [{ reconnecting: true }, "重连中"],
    [{ reconnecting: true, needsVerify: true }, "待核对"],
    [{ needsVerify: true, stopping: true }, "停止中"],
    [{ live: false }, "连接中断"],
    [{ live: false, stopped: true }, "停止中"],
    [{ live: false, detail: localSnapshot(detail, true) }, "停止中"],
    [{ live: false, detail: localSnapshot(detail, false) }, "意外中断"],
  ]) {
    const inline = deriveTimelineSummary({ ...state, ...overrides });
    const dialog = deriveTimelineSummary({ ...state, ...overrides, steps });
    assert.equal(inline.statusLabel, label);
    assert.equal(dialog.statusLabel, label);
    assert.equal(dialog.tone, inline.tone);
  }
});

test("未知根状态与跳过不冒充成功，不展示上游状态和原因", () => {
  const ended = { live: false, stopped: false };
  for (const status of ["future_status", "constructor", "secret-token", null]) {
    const summary = deriveTimelineSummary({
      ...ended,
      run: { ...run, status, reason: "secret_reason" },
    });
    assert.deepEqual(summary, { tone: "neutral", statusLabel: "状态未知" });
  }
  assert.equal(
    deriveTimelineSummary({ ...ended, run: { ...run, status: "skipped" } }).statusLabel,
    "已跳过",
  );
});

test("#24 流中显示最新工具动作，部分采纳按实际回执展示", () => {
  let calls = applyPublicToolEvent([], { type: "tool_call", call_id: "p1", name: "read_file" });
  calls = applyPublicToolEvent(calls, { type: "tool_call", call_id: "p2", name: "propose_studio" });
  const live = deriveTimelineSummary({ live: true, stopped: false, calls });
  assert.equal(live.headline, "预演活动 PDF 的改动");
  const partial = "已采纳第 2 项（1/2），原 PDF 保持不变。";
  calls = applyPublicToolEvent(calls, {
    type: "tool_result",
    call_id: "p2",
    name: "propose_studio",
    ok: true,
    summary: partial,
  });
  const steps = buildTimelineSteps({ traceSteps: [], calls, live: true, now: null });
  assert.equal(steps[1].summary, partial);
  assert.equal(
    deriveTimelineSummary({ live: true, stopped: false, calls, steps }).headline,
    "阅读文献片段，核对原文",
  );
});
