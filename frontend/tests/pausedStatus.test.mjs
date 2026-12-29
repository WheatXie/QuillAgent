import assert from "node:assert/strict";
import test from "node:test";
import { groupPauses, pauseKind, pausedStatus } from "../src/shell/pausedStatus.ts";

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

test("失效进度只进历史，重问成功也不凭相同问句删除旧断点", () => {
  const old = { id: "old", question: "核对", resumable: false };
  const live = { ...old, id: "new", resumable: true };
  assert.deepEqual(groupPauses([old]), { active: [], history: [old] });
  assert.deepEqual(groupPauses([old, live]), { active: [live], history: [old] });
});

test("待核查的操作优先于普通暂停，失效与异常标志组合也不会被折叠", () => {
  const live = { id: "a", resumable: true };
  const review = { id: "b", action_unconfirmed: true, resumable: false };
  const ambiguous = { ...review, id: "c", resumable: true };
  assert.equal(pauseKind(ambiguous), "review");
  assert.equal(pauseKind(live), "resume");
  assert.deepEqual(groupPauses([live, review, ambiguous]), {
    active: [review, ambiguous, live],
    history: [],
  });
});
