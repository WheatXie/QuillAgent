import assert from "node:assert/strict";
import test from "node:test";
import { feedbackAnswers, memoryReview, procedureActions } from "../src/shell/memoryReview.ts";

test("约定审阅带回当前版本，冲突后不会自动覆盖或重试", async (t) => {
  const requests = [];
  t.mock.method(globalThis, "fetch", async (url, init) => {
    requests.push([url, init.method, init.body && JSON.parse(init.body)]);
    if (init.method !== "GET")
      return Response.json({ code: 40948, message: "已变化" }, { status: 409 });
    return Response.json(
      url === "/api/memory"
        ? { enabled: true, version: 2 }
        : { global_enabled: true, version: "review", items: [] },
    );
  });
  const api = memoryReview("p");
  const view = await api.read();
  await assert.rejects(api.change(view, "/items/i/confirm", {}), { code: 40948 });
  assert.deepEqual(requests.slice(2), [
    ["/api/projects/p/memory/items/i/confirm", "POST", { version: "review" }],
  ]);
});

test("反馈只选同会话有有效来源的回答，提交时只带指针、反馈和版本", async (t) => {
  const ref = {
    kind: "evidence",
    file_id: "f",
    file_hash: "hash",
    block_id: "b",
    parse_revision: 1,
    evidence_ids: ["E1"],
    locatable: true,
  };
  const row = {
    role: "assistant",
    id: "m",
    session_id: "s",
    research_context: { enabled: true },
    refs: [ref],
  };
  const messages = [
    row,
    { ...row, id: "before-enable" },
    { ...row, id: "write" },
    { ...row, id: "previous-generation" },
    { ...row, id: "user", role: "user" },
    { ...row, id: "cross", session_id: "other" },
    { ...row, id: "no-source", refs: [] },
    { ...row, id: "old", refs: [{ ...ref, parse_revision: 2 }] },
  ];
  const files = [{ id: "f", status: "ready", parse_revision: 1 }];
  assert.deepEqual(feedbackAnswers(messages, files, "s"), []);
  assert.deepEqual(feedbackAnswers(messages, files, "s", []), []);
  const eligible = ["m", "user", "cross", "no-source", "old"];
  assert.deepEqual(feedbackAnswers(messages, files, "s", eligible), [row]);
  assert.deepEqual(feedbackAnswers(messages, [{ ...files[0], status: "stale" }], "s", ["m"]), []);
  const body = { message_id: "m", signal: "correction", behavior: "source_before_claim" };
  t.mock.method(globalThis, "fetch", async (url, init) => {
    assert.equal(url, "/api/sessions/s/procedures/feedback");
    assert.deepEqual(JSON.parse(init.body), { version: "v", ...body });
    return Response.json({ version: "new", items: [] });
  });
  const result = await memoryReview("p", "s").change(
    { version: "v", items: [], enabled: true },
    "/feedback",
    body,
  );
  assert.equal(result.version, "new");
});

test("只有待审步骤能批准，冲突和失效步骤只能遗忘", () => {
  assert.deepEqual(Object.keys(procedureActions("pending")), ["approve", "reject", "forget"]);
  assert.deepEqual(Object.keys(procedureActions("approved")), ["revoke", "forget"]);
  for (const status of ["stale", "conflict", "observing", "revoked", "rejected"]) {
    assert.deepEqual(Object.keys(procedureActions(status)), ["forget"]);
  }
});
