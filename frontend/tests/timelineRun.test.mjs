import assert from "node:assert/strict";
import test from "node:test";
import { timelineRun } from "../src/shell/timelineRun.ts";

const step = (id, kind = "model", parents = [], start = 0, duration = 100, extra = {}) => ({
  id,
  kind,
  parents,
  start,
  duration,
  label: id,
  status: duration === null ? "running" : "completed",
  statusLabel: "",
  reason: null,
  reasonLabel: null,
  locationBadges: [],
  tokens: null,
  ...extra,
});

test("uses the nearest real agent in a nested parent chain", () => {
  const run = timelineRun(
    [
      step("scout", "agent", [], 100, 900),
      step("reviewer", "agent", ["scout"], 200, 600),
      step("evidence", "model", ["scout", "reviewer"], 300, 200, { tokens: 42 }),
    ],
    1_500,
    false,
  );
  assert.equal(run.spans.find((span) => span.id === "evidence").agentId, "reviewer");
  assert.deepEqual(
    run.handoffs.map(({ from, to }) => [from, to]),
    [
      ["main", "scout"],
      ["scout", "reviewer"],
      ["reviewer", "scout"],
      ["scout", "main"],
    ],
  );
});

test("merges overlapping top-level branches into one main waiting span", () => {
  const run = timelineRun(
    [step("scout", "agent", [], 100, 600), step("reviewer", "agent", [], 300, 500)],
    1_000,
    false,
  );
  const waits = run.spans.filter((span) => span.agentId === "main" && span.kind === "waiting");
  assert.deepEqual(
    waits.map(({ start, end }) => [start, end]),
    [[0.1, 0.8]],
  );
  assert.equal(run.duration, 1);
});

test("keeps synchronous spans and denied outcomes distinct from errors without summing parent time", () => {
  const run = timelineRun(
    [
      step("sync", "model", [], 100, 0, { tokens: 0 }),
      step("denied", "tool", [], 200, 0, { status: "cancelled", statusLabel: "审批被拒" }),
      step("broken", "tool", [], 300, 0, { status: "failed", reasonLabel: "调用失败" }),
      step("parallel-a", "agent", [], 400, 2_000),
      step("parallel-b", "agent", [], 500, 3_000),
    ],
    5_000,
    false,
  );
  assert.deepEqual(
    [
      run.duration,
      run.spans.find((span) => span.id === "sync").start,
      run.spans.find((span) => span.id === "sync").end,
    ],
    [5, 0.1, 0.1],
  );
  assert.equal(run.spans.find((span) => span.id === "denied").status, undefined);
  assert.equal(run.spans.find((span) => span.id === "broken").status, "failed");
});

test("sorts known spans and emits tokens only for safe nonnegative model counts", () => {
  const run = timelineRun(
    [
      step("late", "model", [], 900, 100, { tokens: 12 }),
      step("unknown", "model", [], null, 100, { tokens: 20 }),
      step("early", "model", [], 100, 100, { tokens: 0 }),
      step("tool", "tool", [], 400, 100, { tokens: 55 }),
      step("invalid", "model", [], 600, 100, { tokens: -1 }),
    ],
    1_500,
    false,
  );
  assert.deepEqual(
    run.spans.map(({ id }) => id),
    ["early", "tool", "invalid", "late"],
  );
  assert.deepEqual(
    run.spans.filter((span) => "tokens" in span).map(({ tokens }) => tokens),
    [0, 12],
  );
});

test("keeps an open approval child open without inventing child handoffs or closure", () => {
  const run = timelineRun(
    [
      step("scout", "agent", [], 100, null),
      step("finished-tool", "tool", ["scout"], 200, 100),
      step("pending-approval", "approval", ["scout"], 400, null),
    ],
    1_000,
    true,
  );
  const approval = run.spans.find((span) => span.id === "pending-approval");
  assert.equal(approval.agentId, "scout");
  assert.equal(approval.kind, "waiting");
  assert.equal("end" in approval, false);
  assert.deepEqual(
    run.handoffs.map(({ from, to }) => [from, to]),
    [["main", "scout"]],
  );
});

const mainWaits = (run) =>
  run.spans
    .filter((s) => s.agentId === "main" && s.kind === "waiting")
    .map(({ start, end }) => [start, end]);

test("subtracts main work from overlapping branches and places the first return next to main", () => {
  const run = timelineRun(
    [
      step("search", "tool", [], 760, 360, { status: "failed" }),
      step("retry", "tool", [], 1180, 420),
      step("scout", "agent", [], 1050, 19500),
      step("review", "agent", [], 2850, 14000),
    ],
    24000,
    false,
  );
  assert.deepEqual(mainWaits(run), [
    [1.12, 1.18],
    [1.6, 20.55],
  ]);
  assert.deepEqual(
    run.agents.map((a) => a.id),
    ["main", "review", "scout"],
  );
  assert.deepEqual(
    run.handoffs.map(({ from, to, at }) => [from, to, at]),
    [
      ["main", "scout", 1.05],
      ["main", "review", 2.85],
      ["review", "main", 16.85],
      ["scout", "main", 20.55],
    ],
  );
});

test("an open branch waits only until each main task starts", () => {
  const run = timelineRun(
    [
      step("branch", "agent", [], 100, null),
      step("done", "tool", [], 300, 200),
      step("active", "model", [], 800, null),
    ],
    1200,
    true,
  );
  assert.deepEqual(mainWaits(run), [
    [0.1, 0.3],
    [0.5, 0.8],
  ]);
  assert.equal(run.handoffs.length, 1);
  assert.equal("end" in run.spans.find((s) => s.id === "active"), false);
});

test("live spans can supply elapsed time before the first clock tick, untimed history cannot", () => {
  const run = timelineRun([step("open", "model", [], 0, 300, { status: "running" })], 0, true);
  assert.equal(run.duration, 0.3);
  assert.equal("end" in run.spans[0], false);
  for (const time of [undefined, null]) {
    assert.equal(
      timelineRun([{ ...step("legacy"), start: time, duration: time }], time, false),
      null,
    );
  }
});

test("elapsed normalizes a missing historical duration to null", async () => {
  const { elapsed } = await import("../src/shell/runTrace.ts");
  assert.equal(elapsed({ status: "completed", duration_ms: undefined }, null), null);
});
