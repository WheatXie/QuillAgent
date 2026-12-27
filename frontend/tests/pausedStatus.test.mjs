import assert from "node:assert/strict";
import test from "node:test";
import { pausedStatus } from "../src/shell/pausedStatus.ts";

test("协作查到两条证据，主助手零轮也能看见成果", () => {
  const task = { team: true, resumable: true, steps: 0, evidence: 2 };
  assert.equal(pausedStatus(task), "已保存 2 条协作证据");
  assert.equal(pausedStatus({ ...task, evidence: 0 }), "已保存问题");
  assert.equal(pausedStatus({ ...task, steps: 1 }), "已查 1 轮 · 2 条证据");
});

test("中断写入不能引导用户从旧断点重试", () => {
  const task = { resumable: false, steps: 1, evidence: 2, limited: true };
  assert.match(pausedStatus(task), /已变化/);
  const status = pausedStatus({ ...task, action_unconfirmed: true });
  assert.match(status, /可能已执行/);
  assert.match(status, /核对结果，丢弃进度后重新提问/);
});
