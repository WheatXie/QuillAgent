import assert from "node:assert/strict";
import test from "node:test";
import { mcpError, requestMcp, toolArguments } from "../src/shell/mcp.ts";

const tool = {
  name: "lookup",
  parameters: [
    { name: "q", type: "string", required: true },
    { name: "n", type: "integer", required: false },
    { name: "score", type: "number", required: false },
    { name: "all", type: "boolean", required: false },
  ],
};

test("只按目录投影标量，保留 0 和 false，略过空选项，拒绝越界与隐式转换", () => {
  const fields = new FormData();
  fields.set("q", " 论文 ");
  fields.set("outside", "忽略");
  fields.set("n", "0");
  fields.set("score", "");
  fields.set("all", "false");
  assert.deepEqual(toolArguments(tool, fields), { q: " 论文 ", n: 0, all: false });
  fields.set("score", "0.7");
  assert.equal(toolArguments(tool, fields).score, 0.7);
  for (const [key, value] of [
    ["n", "1.1"],
    ["score", "1e50"],
    ["all", "0"],
    ["q", ""],
  ]) {
    const old = fields.get(key);
    fields.set(key, value);
    assert.throws(() => toolArguments(tool, fields));
    fields.set(key, old);
  }
});

test("按会话发现、预演，只提交预演凭据和决定，外部文本原样返回", async (t) => {
  const preview = { approval_id: "a", tool: "lookup", arguments: { q: "标准化" }, expires_in: 30 };
  const text = "<img src=x> [外部](file:///tmp)";
  const replies = [
    { discovery_id: "d", tools: [tool], expires_in: 120 },
    preview,
    { text: null },
    { ...preview, approval_id: "b" },
    { text },
  ];
  const fetch = t.mock.method(globalThis, "fetch", async () => Response.json(replies.shift()));
  const signal = new AbortController().signal;
  const run = (request) => requestMcp("p", "s", request, signal);
  const { catalog } = await run({ kind: "discover" });
  const fields = new FormData();
  fields.set("q", "原值");
  for (const approve of [false, true]) {
    const review = await run({
      kind: "preview",
      discoveryId: catalog.discovery_id,
      tool: catalog.tools[0],
      fields,
    });
    assert.deepEqual(review.preview.arguments, preview.arguments);
    const result = await run({ kind: "decide", approvalId: review.preview.approval_id, approve });
    assert.deepEqual(result, { kind: "finished", text: approve ? text : null });
  }
  const proposal = { discovery_id: "d", tool: "lookup", arguments: { q: "原值" } };
  assert.deepEqual(
    fetch.mock.calls.map(({ arguments: [url, opt] }) => {
      assert.equal(opt.method, "POST");
      assert.equal(opt.signal, signal);
      assert.ok(url.startsWith("/api/projects/p/sessions/s/mcp/"));
      return [url.split("/").at(-1), JSON.parse(opt.body)];
    }),
    [
      ["discover", { allow_external: true }],
      ["preview", proposal],
      ["decide", { approval_id: "a", approve: false }],
      ["preview", proposal],
      ["decide", { approval_id: "b", approve: true }],
    ],
  );
});

test("空目录、未配置、过期和未知回执均不自动重发", async (t) => {
  const replies = [
    Response.json({ discovery_id: "d", tools: [], expires_in: 30 }),
    Response.json({ code: 40965 }, { status: 409 }),
    Response.json({ code: 40966 }, { status: 409 }),
    Response.json({}),
  ];
  const fetch = t.mock.method(globalThis, "fetch", async () => replies.shift());
  const run = (request) => requestMcp("p", "s", request, new AbortController().signal);
  const discover = { kind: "discover" };
  const decide = { kind: "decide", approvalId: "a", approve: true };
  assert.equal((await run(discover)).kind, "start");
  for (const [request, hint] of [
    [discover, "未启用"],
    [decide, "失效"],
    [decide, "不会重发"],
  ]) {
    await assert.rejects(run(request), (error) => mcpError(error, request).includes(hint));
  }
  assert.equal(fetch.mock.callCount(), 4);
});
