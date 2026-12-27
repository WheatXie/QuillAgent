import test from "node:test";
import assert from "node:assert/strict";
import { panelModule, sessionsPanel, settingsPanel } from "../src/shell/panelModules.ts";

test("加载应用外壳不会主动打开会话或设置", () => {
  assert.equal(sessionsPanel.get(), "idle");
  assert.equal(settingsPanel.get(), "idle");
});

test("悬停、聚焦和直接打开共用同一次导入，已加载模块不会被替换", async (t) => {
  const ready = Promise.withResolvers();
  const load = t.mock.fn(() => ready.promise);
  const panel = panelModule(load);
  const changes = [];
  panel.subscribe(() => changes.push(panel.get()));
  assert.equal(load.mock.callCount(), 0);
  panel.prepare();
  panel.prepare();
  panel.prepare();
  assert.equal(panel.get(), "loading");
  assert.equal(load.mock.callCount(), 1);
  const module = { component: "会话" };
  ready.resolve(module);
  await ready.promise;
  const before = panel.get();
  panel.prepare();
  assert.deepEqual(changes, ["loading", { module }]);
  assert.equal(panel.get(), before);
  assert.equal(load.mock.callCount(), 1);
});

test("首次导入失败保留就地重试，离开的订阅不再收到通知", async () => {
  const attempts = [Promise.withResolvers(), Promise.withResolvers()];
  let index = 0;
  const panel = panelModule(() => attempts[index++].promise);
  const changes = [];
  const unsubscribe = panel.subscribe(() => changes.push(panel.get()));
  panel.prepare();
  attempts[0].reject(Error("暂不可用"));
  await assert.rejects(attempts[0].promise);
  assert.equal(panel.get(), "failed");
  unsubscribe();
  panel.prepare();
  attempts[1].resolve({ component: "设置" });
  await attempts[1].promise;
  assert.deepEqual(panel.get(), { module: { component: "设置" } });
  assert.deepEqual(changes, ["loading", "failed"]);
  assert.equal(index, 2);
});
