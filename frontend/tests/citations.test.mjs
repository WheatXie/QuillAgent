import assert from "node:assert/strict";
import test from "node:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import Markdown from "react-markdown";
import gfm from "remark-gfm";
import { citationText } from "../src/shell/citationText.ts";

function render(text) {
  return renderToStaticMarkup(
    createElement(Markdown, { remarkPlugins: [gfm], rehypePlugins: [citationText] }, text),
  );
}
test("只给有证据的句子加链接，保留行内加粗和小数", () => {
  const html = render("这是背景。误差从 **2.5%** 降到 1.4% [E2][E4]。另一组有改善。[E3]");
  assert.match(
    html,
    /这是背景。<span data-evidence="\[E2\]\[E4\]">误差从 <strong>2.5%<\/strong> 降到 1.4% /,
  );
  assert.match(html, /。<span data-evidence="\[E3\]">另一组有改善。<\/span>/);
});
test("列表和表格均能标记，代码及外链仍保持原样", () => {
  const html = render(
    '- 主张 [E5]\n- 可能的例外 [E6]\n\n|公式|\n|---|\n|甲 [E2]|\n\n`[E3]` 和 [来源 [E4]](https://example.org)\n\n```ts\nconst x="[E1]"\n```',
  );
  assert.equal(html.match(/data-evidence/g)?.length, 3);
  assert.match(html, /<code>\[E3\]<\/code>/);
  assert.match(html, /来源 \[E4\]<\/a>/);
});
test("标记和来源不跨段串联", () => {
  const html = render("A result. Second finding. [E1]\n\n[E2]\n\nNo citation.");
  assert.match(html, /A result\.\s*<span data-evidence="\[E1\]">\s*Second finding\./);
  assert.match(html, /<span data-evidence="\[E2\]"><\/span>/);
});

function renderWithSources(text) {
  return renderToStaticMarkup(
    createElement(
      Markdown,
      {
        remarkPlugins: [gfm],
        rehypePlugins: [[citationText, { sourceIds: ["E1", "E2", "E3", "E4"] }]],
      },
      text,
    ),
  );
}

test("末尾来源区只登记有正文的已知编号，邻接与重复引用去重", () => {
  const html = renderWithSources("本组为 **84%** [E1][E2]。再核 [E1]。\n\n[E3]\n\n[E99]");
  assert.match(html, /<strong>84%<\/strong>/);
  assert.match(html, /<section\b[^>]*data-cited="E1 E2"[^>]*>[\s\S]*<\/section>\s*$/);
  assert.doesNotMatch(html, /<span\b[^>]*data-evidence="\[E3\]"/);
  assert.match(html, /\[E99\]/);
});

test("表格引文进入来源区，代码和链接中的字面编号不参与", () => {
  const html = renderWithSources(
    "| 结果 |\n|---|\n| 通过 [E2] |\n\n`[E3]` 和 [文档 [E4]](https://example.invalid/)",
  );
  assert.match(html, /<code>\[E3\]<\/code>/);
  assert.match(html, /文档 \[E4\]<\/a>/);
  assert.match(html, /<section\b[^>]*data-cited="E2"/);
});
