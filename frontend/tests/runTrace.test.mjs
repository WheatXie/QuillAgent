import assert from "node:assert/strict";
import test from "node:test";
import { api } from "../src/api.ts";
import {
  attention,
  diagnostic,
  elapsed,
  explainStatus,
  laneOrder,
  mergeTrace,
  observedSteps,
  recordedSteps,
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
  const exported = diagnostic(detail);
  assert.doesNotMatch(JSON.stringify(exported), /secret|777/);
  assert.equal(exported.steps[0].citations.retained, 1);
  assert.match(explainStatus("failed", "empty_answer"), /未返回正文/);
  assert.match(explainStatus("skipped", "insufficient_evidence"), /证据不足/);
  assert.match(explainStatus("failed", "unknown_citation"), /未登记/);
  assert.match(explainStatus("failed", "missing_citation"), /未引用/);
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
