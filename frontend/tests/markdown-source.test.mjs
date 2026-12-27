import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import test from "node:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import Markdown from "react-markdown";
import gfm from "remark-gfm";
import { isMarkdown, sourceComponents } from "../src/shell/markdownSource.ts";

// 与 Vite 一样解释这几个纯函数的内部导入，测试不启动开发服务器。
const aliases = new Map([
  ["@/studio/ink", "../src/studio/ink.ts"],
  ["./geometry", "../src/shell/geometry.ts"],
  ["./markdownSource", "../src/shell/markdownSource.ts"],
]);
const hooks = registerHooks({
  resolve(name, context, next) {
    const path = aliases.get(name);
    return next(path ? new URL(path, import.meta.url).href : name, context);
  },
});
const { buildOutline, outlineRows } = await import("../src/shell/outline.ts");
const { locateRef, refChips } = await import("../src/shell/refs.ts");
hooks.deregister();

test("原文保留文本语义，不创建图片、脚本、外链或预加载", () => {
  assert.equal(isMarkdown("观测.MD"), true);
  assert.equal(isMarkdown("观测.md.pdf"), false);
  const raw = [
    "**观测点**",
    "![北坡图](https://example.invalid/telemetry)",
    "[链接](javascript:alert(1))",
    "[外站](https://example.invalid/)",
    '<img src="https://example.invalid/pixel" onerror="alert(1)">',
    "<script>alert(1)</script>",
    '<iframe src="https://example.invalid"></iframe>',
  ].join("\n\n");
  const html = renderToStaticMarkup(
    createElement(Markdown, { components: sourceComponents, remarkPlugins: [gfm] }, raw),
  );
  assert.match(html, /<strong>观测点<\/strong>/);
  assert.match(html, /图片 · 北坡图/);
  assert.doesNotMatch(html, /<(?:script|img|iframe|link|a)\b|telemetry|javascript:/i);
});

function block(number, text, level = 0) {
  return {
    id: "md_" + number + "_aabb",
    reading_order: number - 1,
    parse_revision: 3,
    page: 1,
    level,
    type: level ? "title" : "text",
    text,
    bbox: [0, 0, 0, 0],
    lines: [],
  };
}

const blocks = [
  block(1, "前言", 1),
  block(2, "记录", 3),
  block(3, "记录", 3),
  block(4, "青岚标尺"),
];
const doc = {
  file_id: "file",
  parse_revision: 3,
  engine: "markdown",
  page_count: 1,
  pages: [],
  outline: blocks.slice(0, 3).map((b) => ({ page: b.page, level: b.level, title: b.text })),
  blocks,
};

test("只有逻辑页的资料保留同名章节与跳级标题，并按块跳转", () => {
  const rows = outlineRows(buildOutline(doc));
  assert.deepEqual(
    rows.map((r) => r.depth),
    [0, 1, 1],
  );
  assert.deepEqual(
    rows.map((r) => r.entry.paragraph),
    [1, 2, 3],
  );
  assert.deepEqual(
    rows.map((r) => r.entry.blockId),
    blocks.slice(0, 3).map((b) => b.id),
  );
});

test("引用按段落区分，拒绝跨文件、旧版、越界和不存在的目标", () => {
  const refs = blocks.slice(2).map((b) => ({
    kind: "evidence",
    locatable: true,
    file_id: doc.file_id,
    parse_revision: doc.parse_revision,
    page: 1,
    block_id: b.id,
    snippet: b.text,
    evidence_ids: ["E1"],
  }));
  const file = { id: doc.file_id, name: "笔记.MD", parse_revision: 3 };
  const chips = refChips(refs, [file], null);
  assert.deepEqual(
    chips.map((c) => c.label),
    ["E1 · 笔记 · 第 3 段", "E1 · 笔记 · 第 4 段"],
  );
  const target = chips[1].target;
  assert.equal(locateRef(target, doc).blockId, blocks[3].id);
  for (const invalid of [
    { fileId: "other" },
    { parseRevision: 2 },
    { page: 2 },
    { blockId: "missing" },
  ]) {
    assert.equal(locateRef({ ...target, ...invalid }, doc), null);
  }
  assert.ok(refChips(refs, [{ ...file, parse_revision: 4 }], null).every((c) => c.disabled));
  assert.ok(refChips(refs, [], null).every((c) => c.disabled));
});

test("PDF 页码与块框仍按原坐标定位", () => {
  const pdf = {
    ...doc,
    engine: "pymupdf",
    blocks: [{ ...blocks[0], id: "blk_pdf", bbox: [12, 22, 45, 60] }],
    pages: [{ page: 1, width: 80, height: 120, rotation: 0 }],
  };
  const [chip] = refChips(
    [{ kind: "evidence", file_id: doc.file_id, block_id: "blk_pdf", page: 1 }],
    [{ id: doc.file_id, name: "论文.pdf" }],
    doc.file_id,
  );
  assert.equal(chip.label, "第 1 页");
  assert.deepEqual(locateRef(chip.target, pdf).bbox, [12, 22, 45, 60]);
});
