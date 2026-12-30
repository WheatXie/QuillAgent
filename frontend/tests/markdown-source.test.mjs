import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import test from "node:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import Markdown from "react-markdown";
import gfm from "remark-gfm";
import {
  activeHeading,
  isMarkdown,
  revealMarkdownBlock,
  sourceComponents,
} from "../src/shell/markdownSource.ts";

import {
  findOccurrences,
  focusOccurrence,
  focusQuote,
  indexMarkdown,
  occurrenceAt,
  occurrenceRange,
  quotedOccurrence,
} from "../src/shell/markdownFocus.ts";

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
const { liveRef, locateRef, refChips } = await import("../src/shell/refs.ts");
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
  assert.equal(locateRef(target, doc).snippet, blocks[3].text);
  for (const invalid of [
    { fileId: "other" },
    { parseRevision: null },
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

test("历史引用随文件树更新，旧版和删除时不可用，同版撤回可恢复", () => {
  const file = { id: doc.file_id, name: "笔记.md", parse_revision: 3, status: "ready" };
  const ref = {
    kind: "evidence",
    file_id: doc.file_id,
    parse_revision: 3,
    block_id: blocks[3].id,
    page: 1,
    evidence_ids: ["E2"],
  };
  const [chip] = refChips([ref], [file], null);
  assert.equal(chip.disabled, false);
  const deleted = liveRef(chip, []);
  assert.equal(deleted.disabled, true);
  assert.match(deleted.label, /已删除/);
  const restored = liveRef(deleted, [{ ...file, name: "新名.md" }]);
  assert.equal(restored.disabled, false);
  assert.match(restored.label, /新名 · 第 4 段/);
  const stale = liveRef(chip, [{ ...file, parse_revision: 4 }]);
  assert.equal(stale.disabled, true);
  assert.match(stale.label, /第 4 段 · 旧版/);
  assert.match(stale.hint, /版本已变化/);
  assert.ok(liveRef(chip, [{ ...file, status: "failed" }]).disabled);
  const [unverified] = refChips([{ ...ref, locatable: false }], [file], null);
  assert.ok(liveRef(unverified, [file]).disabled);
});

test("高视口里同名标题逐一滚到参考线，搜索按正文顺序取得相同目标", () => {
  const viewport = {
    scrollTop: 0,
    clientHeight: 1400,
    getBoundingClientRect: () => ({ top: 75 }),
    querySelector: (selector) =>
      headings.find(
        (item) => selector === '[data-source-block="' + item.dataset.sourceBlock + '"]',
      ),
    querySelectorAll: () => headings,
  };
  const headings = blocks.slice(0, 3).map((block, index) => ({
    ...fixture([block.text]).paragraph,
    dataset: { sourceBlock: block.id },
    getBoundingClientRect: () => ({ top: 75 + 30 + 80 * index - viewport.scrollTop, height: 30 }),
  }));
  assert.equal(activeHeading(viewport, headings), blocks[0].id);
  const hits = findOccurrences(indexMarkdown(viewport), " 记录 ");
  assert.equal(hits.count, 2);
  const matches = [0, 1].map((i) => occurrenceAt(hits, i).section.blockId);
  assert.deepEqual(
    matches,
    blocks.slice(1, 3).map((b) => b.id),
  );
  for (const key of [matches[0], matches[1], matches[0], blocks[0].id]) {
    revealMarkdownBlock(viewport, key);
    assert.equal(activeHeading(viewport, headings), key);
  }
  assert.equal(viewport.scrollTop, 0);
  revealMarkdownBlock(viewport, "md_1_invalid");
  assert.equal(viewport.scrollTop, 0);
});

// 只替代 Node 环境没有的文本节点、Range 和布局。查找、索引、滚动、登记与清理均用正式代码。
function fixture(parts) {
  const registry = new Map();
  const ownerDocument = {
    defaultView: {
      NodeFilter: { SHOW_TEXT: 4 },
      CSS: { highlights: registry },
      Highlight: class {
        constructor(...ranges) {
          this.ranges = ranges;
        }
      },
    },
    createTreeWalker() {
      let next = 0;
      return { nextNode: () => nodes[next++] };
    },
    createRange: () => ({
      setStart(node, offset) {
        this.startContainer = node;
        this.startOffset = offset;
      },
      setEnd(node, offset) {
        this.endContainer = node;
        this.endOffset = offset;
      },
      getBoundingClientRect() {
        return this.startContainer.rect;
      },
    }),
  };
  const nodes = parts.map((textContent) => ({
    textContent,
    ownerDocument,
    rect: { top: 135, height: 18 },
  }));
  const paragraph = { dataset: { sourceBlock: blocks[3].id }, ownerDocument };
  const viewport = {
    scrollTop: 0,
    clientHeight: 300,
    getBoundingClientRect: () => ({ top: 100 }),
    querySelectorAll: () => [paragraph],
  };
  const find = (query) => findOccurrences(indexMarkdown(viewport), query);
  return { viewport, paragraph, nodes, registry, find };
}

test("同段两处数值按完整范围跳转，保留已可见的小标题，关闭查找保留独立引用", () => {
  const { viewport, paragraph, nodes, registry, find } = fixture([
    "前文 0.",
    "261",
    "365",
    " 尾 0.261365",
  ]);
  const hits = find("0.261365");
  assert.equal(hits.count, 2);
  const clearQuote = focusQuote(paragraph, viewport, "前文 **0.261365**");
  const clearFirst = focusOccurrence(viewport, hits, 0);
  assert.equal(viewport.scrollTop, 0);
  const [range] = registry.get("quill-md-current").ranges;
  assert.equal(range.startContainer, nodes[0]);
  assert.equal(range.startOffset, 3);
  assert.equal(range.endContainer, nodes[2]);
  assert.equal(range.endOffset, 3);
  assert.equal(registry.get("quill-md-nearby").ranges.length, 1);
  const clearLast = focusOccurrence(viewport, hits, 1);
  clearFirst();
  const [last] = registry.get("quill-md-current").ranges;
  assert.equal(last.startContainer, nodes[3]);
  assert.equal(last.startOffset, 3);
  assert.equal(last.endOffset, 11);
  clearLast();
  assert.deepEqual([...registry.keys()], ["quill-md-quote"]);
  clearQuote();
  assert.equal(registry.size, 0);
});

test("超长段落完整显示跨节点、跨行短语，第二个结果独立定位", () => {
  const { viewport, nodes, find } = fixture([
    "前".repeat(30000),
    "第二行 青",
    "岚\n 标尺",
    " 青岚 标尺",
  ]);
  viewport.scrollTop = 50;
  nodes[1].rect = { top: 1300, height: 160 };
  nodes[3].rect = { top: 800, height: 18 };
  const hits = find(" 青岚 标尺 ");
  assert.equal(hits.count, 2);
  const range = occurrenceRange(occurrenceAt(hits, 0));
  assert.equal(range.startContainer, nodes[1]);
  assert.equal(range.startOffset, 4);
  assert.equal(range.endContainer, nodes[2]);
  assert.equal(range.endOffset, 5);
  focusOccurrence(viewport, hits, 0)();
  assert.equal(viewport.scrollTop, 1180);
  focusOccurrence(viewport, hits, 1)();
  assert.equal(viewport.scrollTop, 1780);
});

test("表格单元格不能合并为数字，横向溢出的表格与代码滚动到完整命中", () => {
  const { viewport, nodes, find } = fixture(["12", "34", "代码 .*[X]/+?"]);
  for (const node of nodes) {
    const cell = { ownerDocument: node.ownerDocument };
    const scroller = {
      scrollWidth: 1800,
      clientWidth: 240,
      scrollLeft: 0,
      getBoundingClientRect: () => ({ left: 20, right: 260 }),
    };
    node.rect = { ...node.rect, left: 920, right: 960, width: 40 };
    node.parentElement = { closest: (selector) => (selector === "pre, table" ? scroller : cell) };
    node.scroller = scroller;
  }
  assert.equal(find("1234").count, 0);
  for (const [i, query] of ["12", "34", ".*[x]/+?"].entries()) {
    const hits = find(query);
    assert.equal(hits.count, 1);
    focusOccurrence(viewport, hits, 0)();
    assert.equal(nodes[i].scroller.scrollLeft, 800);
  }
});

test("不猜测重复和缺失的摘录，空查询无命中，Unicode 偏移对应原文", () => {
  const { paragraph, find } = fixture(["İ😄 总量", " 17 kg；总量 17 kg"]);
  assert.equal(quotedOccurrence(paragraph, "总量 17 kg"), undefined);
  assert.equal(quotedOccurrence(paragraph, "总量 11 kg"), undefined);
  assert.equal(find(" \n ").count, 0);
  const hit = quotedOccurrence(paragraph, "总量 17 kg；");
  assert.equal(hit.start, 4);
  assert.equal(hit.section.text.slice(hit.start, hit.end), "总量 17 kg；");
});

test("高频字不截断末次命中，仅为当前处及邻近位置生成高亮范围", () => {
  const { viewport, registry, find } = fixture(["文".repeat(50000)]);
  const hits = find("文");
  assert.equal(hits.count, 50000);
  const clear = focusOccurrence(viewport, hits, 49999);
  assert.equal(registry.get("quill-md-current").ranges[0].endOffset, 50000);
  assert.ok(registry.get("quill-md-nearby").ranges.length < 100);
  clear();
});

test("粘贴五万字短语不受正则长度限制，引用重叠时仍需段落兜底", () => {
  const phrase = "a".repeat(50000);
  const { find, paragraph } = fixture(["开头", phrase, "结尾"]);
  const hits = find(phrase);
  assert.equal(hits.count, 1);
  const range = occurrenceRange(occurrenceAt(hits, 0));
  assert.equal(range.endOffset, 50000);
  assert.equal(quotedOccurrence(paragraph, "a".repeat(49999)), undefined);
});

test("短语接近一屏时先缩小留白，避免最后一行或最右一列被截掉", () => {
  const { viewport, nodes, find } = fixture(["宽表"]);
  const scroller = {
    scrollWidth: 1800,
    clientWidth: 240,
    scrollLeft: 0,
    getBoundingClientRect: () => ({ left: 20, right: 260 }),
  };
  nodes[0].rect = { left: 420, right: 656, width: 236, top: 800, height: 290 };
  nodes[0].parentElement = { closest: (selector) => (selector === "pre, table" ? scroller : null) };
  focusOccurrence(viewport, find("宽表"), 0)();
  assert.equal(scroller.scrollLeft, 398);
  assert.equal(viewport.scrollTop, 695);
});

test("两篇第一页的行内徽标与读屏来源可区分，块内行号从一数起", () => {
  const files = [
    { id: "a", name: "多轮检索的证据边界.pdf", parse_revision: 3 },
    { id: "b", name: "Long Context Evaluation in Medicine.pdf", parse_revision: 3 },
  ];
  const refs = files.map((file, index) => ({
    kind: "evidence",
    file_id: file.id,
    parse_revision: 3,
    block_id: "same",
    page: 1,
    line_start: 0,
    line_end: index * 2,
    evidence_ids: ["E" + (index + 1)],
    snippet: "命中率 84%",
  }));
  const [first, second] = refChips(refs, files, "a");
  assert.deepEqual([first.badge, second.badge], ["E1·1页", "E2·1页"]);
  assert.equal(first.location, "E1 · 多轮检索的证据边界.pdf · 第 1 页 · 块内第 1 行");
  assert.equal(
    second.location,
    "E2 · Long Context Evaluation in Medicine.pdf · 第 1 页 · 块内第 1–3 行",
  );
  assert.equal(second.hint, second.location + " · 命中率 84%");
  assert.notEqual(first.target.ink, second.target.ink);
  assert.equal(first.target.fileId, "a");
  assert.equal(second.target.fileId, "b");
  const renamed = liveRef(second, [{ ...files[1], name: "新文件名.pdf" }]);
  assert.match(renamed.location, /新文件名.pdf/);
  assert.doesNotMatch(renamed.hint, /Long Context/);
  assert.match(liveRef(second, []).location, /原文已删除/);
  assert.doesNotMatch(liveRef(second, []).hint, /Long Context/);
});

test("同一落点的多个编号只显示正文所引，Markdown 不把逻辑页当物理页", () => {
  const file = { id: doc.file_id, name: "笔记.md", parse_revision: 3 };
  const ref = {
    kind: "evidence",
    file_id: file.id,
    block_id: blocks[3].id,
    page: 1,
    parse_revision: 3,
    evidence_ids: ["E2"],
    line_start: 2,
    line_end: 1,
  };
  const [chip] = refChips([ref, { ...ref, evidence_ids: ["E3"] }], [file], file.id);
  const marked = liveRef(chip, [file], ["E3", "E3", "E8"]);
  assert.equal(marked.badge, "E3·4段");
  assert.equal(marked.location, "E3 · 笔记.md · 第 4 段");
  assert.doesNotMatch(marked.hint, /第 1 页|行|E2|E8/);
  assert.deepEqual(chip.evidenceIds, ["E2", "E3"]);
  assert.equal(marked.target, chip.target);
  const [missing] = refChips([{ ...ref, block_id: "no-paragraph" }], [file], null);
  assert.equal(missing.disabled, true);
  assert.doesNotMatch(missing.location, /第 1 页/);
});

function readerPdfCase() {
  const file = { id: doc.file_id, name: "台架.pdf", parse_revision: 3, status: "ready" };
  const lines = [
    { text: "冷台记录保压时间为 32 s。", bbox: [4, 8, 75, 16] },
    { text: "热台记录保压时间为 57 s。", bbox: [4, 22, 75, 30] },
    { text: "冷台记录保压时间为 32 s。", bbox: [4, 70, 75, 78] },
  ];
  const pdf = {
    ...doc,
    engine: "pymupdf",
    pages: [{ page: 1, width: 80, height: 120, rotation: 0 }],
    blocks: [
      { id: "bottom", page: 1, lines: lines.slice(2), parse_revision: 3 },
      { id: "top", page: 1, lines: lines.slice(0, 2), parse_revision: 3 },
    ],
  };
  const ref = {
    kind: "evidence",
    file_id: file.id,
    page: 1,
    block_id: "top",
    parse_revision: 3,
    evidence_ids: ["E1"],
    snippet: lines[0].text,
  };
  const sources = (rows, id) =>
    refChips(rows, [file], file.id)
      .filter((c) => c.evidenceIds?.includes(id))
      .map((c) => liveRef(c, [file], [id]));
  return { pdf, ref, lines, sources };
}

test("同页同编号按块与行回到三处，重复句不串段", () => {
  const { pdf, ref, lines, sources } = readerPdfCase();
  const rows = [
    { ...ref, line_start: 0, line_end: 0 },
    { ...ref, snippet: lines[1].text, line_start: 1, line_end: 1 },
    { ...ref, block_id: "bottom", line_start: 0, line_end: 0 },
  ];
  const hits = sources(rows, "E1").map((c) => locateRef(c.target, pdf).bbox);
  assert.deepEqual(
    hits,
    lines.map((line) => line.bbox),
  );
});

test("同块缺行号时两个编号各按唯一摘录落行，不借用首条", () => {
  const { pdf, ref, lines, sources } = readerPdfCase();
  const second = { ...ref, evidence_ids: ["E2"], snippet: lines[1].text };
  for (const rows of [
    [ref, second],
    [second, ref],
  ]) {
    const [chip] = sources(rows, "E2");
    assert.deepEqual(locateRef(chip.target, pdf).bbox, lines[1].bbox);
  }
});

test("同一位置的禁用来源不能借另一个编号跳转，也不应禁用有效来源", () => {
  const { ref, sources } = readerPdfCase();
  const unavailable = { ...ref, evidence_ids: ["E2"], locatable: false };
  for (const rows of [
    [ref, unavailable],
    [unavailable, ref],
  ]) {
    const enabled = (id) => sources(rows, id).some((c) => !c.disabled && c.target);
    assert.equal(enabled("E1"), true);
    assert.equal(enabled("E2"), false);
  }
});
