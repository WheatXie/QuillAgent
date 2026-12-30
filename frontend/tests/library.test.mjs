import assert from "node:assert/strict";
import test from "node:test";
import {
  active,
  importPaper,
  jobStatus,
  keywords,
  libraryError,
  searchPapers,
  uploadBatch,
  waiting,
} from "../src/shell/library.ts";

test("检索只发送预览关键词和单次同意，单条导入仅带候选句柄", async (t) => {
  const candidates = Array.from({ length: 6 }, (_, i) => ({
    candidate_id: String(i),
    title: "<img>",
  }));
  const fetch = t.mock.method(globalThis, "fetch", async () => Response.json({ candidates }));
  const signal = new AbortController().signal;
  for (const text of [" ", "+", "https://example.org", "词".repeat(161)]) {
    await assert.rejects(searchPapers("demo", text, signal));
  }
  assert.equal(fetch.mock.callCount(), 0);
  assert.equal(keywords("词".repeat(160)).length, 160);
  const rows = await searchPapers("demo", "  模型   RAG  ", signal);
  assert.deepEqual(rows, candidates.slice(0, 5));
  await importPaper("demo", rows[2].candidate_id);
  assert.deepEqual(
    fetch.mock.calls.map(({ arguments: [url, options] }) => [
      url,
      options.method,
      JSON.parse(options.body),
    ]),
    [
      ["/api/projects/demo/arxiv/search", "POST", { query: "模型 RAG", allow_external: true }],
      ["/api/projects/demo/arxiv/import", "POST", { candidate_id: "2", confirm_import: true }],
    ],
  );
});

test("候选过期后保留服务端提示，不自动重查", async (t) => {
  const fetch = t.mock.method(globalThis, "fetch", async () =>
    Response.json({ code: 40959, message: "候选已失效，请重新检索并确认" }, { status: 409 }),
  );
  await assert.rejects(importPaper("demo", "old"), (error) =>
    libraryError(error).includes("重新检索"),
  );
  assert.equal(fetch.mock.callCount(), 1);
});

test("批量上传保留目录、优先级和顺序，部分拒收对应原始文件名", async (t) => {
  const files = ["a.pdf", "b.md"].map((name) => new File(["test"], name));
  const fetch = t.mock.method(globalThis, "fetch", async () =>
    Response.json([{ id: "a" }, { code: 40005, message: "空文件" }]),
  );
  assert.deepEqual(await uploadBatch("demo", { files, dirId: "d" }, 100), ["b.md · 空文件"]);
  const [url, { method, body }] = fetch.mock.calls[0].arguments;
  assert.equal(url, "/api/projects/demo/files/batch");
  assert.equal(method, "POST");
  assert.equal(body.get("dir_id"), "d");
  assert.equal(body.get("priority"), "100");
  assert.deepEqual(
    body.getAll("files").map((f) => f.name),
    ["a.pdf", "b.md"],
  );
});

test("退避时仍可改优先级，运行中不可改，终态停止轮询", () => {
  const job = { status: "retrying", backoff_seconds: 4, retry_at: "2026-01-01T07:00:00" };
  assert.equal(waiting(job), true);
  assert.match(jobStatus(job), /退避 4 秒/);
  assert.equal(waiting({ status: "running" }), false);
  for (const status of ["queued", "retrying", "running"]) assert.equal(active({ status }), true);
  for (const status of ["succeeded", "isolated", "cancelled"])
    assert.equal(active({ status }), false);
});

test("增强期间的 100% 属于快版，增强结束也可能没有补齐结构", () => {
  const job = { stage: "enrich", status: "running", progress: 100 };
  assert.equal(jobStatus(job), "进行中");
  const file = { status: "ready", engine: "pymupdf" };
  assert.match(jobStatus({ ...job, status: "succeeded" }, file), /快版可读/);
});
