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
