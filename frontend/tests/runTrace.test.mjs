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
    body: { ...agent, team: true },
  });
  assert.equal("team" in requests[2].body, false);
  assert.equal("team" in requests[3].body, false);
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
