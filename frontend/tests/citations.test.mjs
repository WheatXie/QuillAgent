import { citationFocus } from "../src/shell/citationFocus.ts";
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

function focusPairs(text, snippets) {
  return citationFocus(text, snippets).map(({ start, end, source }) => [
    text.slice(start, end),
    source,
  ]);
}

test("同页两处量值分别指向各自摘录，按回答顺序返回", () => {
  const text = "对照组为 84%，试验组为 91.5%。";
  assert.deepEqual(focusPairs(text, ["试验组回收率为 91.5%。", "对照组回收率为 84%。"]), [
    ["84%", 1],
    ["91.5%", 0],
  ]);
});

test("量值匹配保留负号，拒绝数字片段、缺失百分号和不同单位", () => {
  assert.deepEqual(focusPairs("偏差为 -18%。", ["测得 18%。", "测得 -18%。"]), [["-18%", 1]]);
  for (const [text, source] of [
    ["偏差为 18%。", "偏差为 -18%。"],
    ["比例为 84%。", "读数为 184% 和 0.84%。"],
    ["比例为 84%。", "计数为 84。"],
    ["耗时为 12 ms。", "耗时为 12 s。"],
  ]) {
    assert.deepEqual(focusPairs(text, [source]), [], text);
  }
});

test("多个来源同值时不猜落点，长句意译不标成原话", () => {
  assert.deepEqual(focusPairs("回收率为 84%。", ["甲组 84%。", "乙组 84%。"]), []);
  assert.deepEqual(
    focusPairs("样机在复核时表现各异，采集方式也不同，还需结合各批次的工况解读。", [
      "不同负载下的回收率随批次改变。",
    ]),
    [],
  );
});

test("短句逐字命中时保留对应来源", () => {
  assert.deepEqual(focusPairs("复核时沿用同一夹具", ["更换设备。", "复核时沿用同一夹具。"]), [
    ["复核时沿用同一夹具", 1],
  ]);
});

test("回答或摘录显式否定的数值不互标", () => {
  const yes = "回收率为 84%。";
  const no = "回收率并非 84%。";
  assert.deepEqual(focusPairs(yes, [no]), []);
  assert.deepEqual(focusPairs(no, [yes]), []);
});

test("复合单位和区间不能与前半段量值互标", () => {
  for (const [a, b] of [
    ["18 s", "18 s⁻¹"],
    ["12 ms", "12 ms/批"],
    ["0.24", "0.24-0.27"],
  ]) {
    assert.deepEqual(focusPairs(a, [b]), [], b);
    assert.deepEqual(focusPairs(b, [a]), [], a);
  }
});

test("短句不能截去否定、后续限定或只命中回答的前置分句", () => {
  const quote = "仅实验组通过复测";
  for (const source of ["并非仅实验组通过复测。", "仅实验组通过复测后方可继续。"]) {
    assert.deepEqual(focusPairs(quote, [source]), [], source);
  }
  assert.deepEqual(focusPairs(quote + "，但结果尚待核实。", [quote + "。"]), []);
});

test("引句不含引号和句号，等值量保留回答中的原始写法", () => {
  const quote = "复核时沿用同一夹具";
  assert.deepEqual(focusPairs("“" + quote + "。”", [quote + "。"]), [[quote, 0]]);
  assert.deepEqual(focusPairs("1,200 kg、12 ms、84％。", ["1200 kg", "12ms", "84%"]), [
    ["1,200 kg", 0],
    ["12 ms", 1],
    ["84％", 2],
  ]);
});

test("已核实页码排在句末标点之后，保留粗体和未知标记", () => {
  const html = renderWithSources("测得 **84%** [E1]。复测结果 [E2][E3]，仍须核实 [E99]。");
  assert.match(html, /<strong>84%<\/strong>。<\/span>/);
  assert.match(html, /复测结果，<\/span>/);
  assert.match(html, /\[E99\]">仍须核实 <\/span>。/);
});

test("显式样本量允许短整数，页码、年份及否定表述不标", () => {
  const answer = "2025 年第 12 页的样本量为 48。";
  assert.deepEqual(focusPairs(answer, ["2025 年第 12 页报告 N=48。"]), [["48", 0]]);
  assert.deepEqual(focusPairs("误差不等于 24%。", ["误差为 24%。"]), []);
  assert.deepEqual(focusPairs("Accuracy was 43%.", ["Accuracy wasn't 43%."]), []);
});

function e1Focus(markdown, snippet) {
  const html = renderWithSources(markdown);
  const bodies = html.matchAll(/<span\b[^>]*data-evidence="\[E1\]"[^>]*>(.*?)<\/span>/gs);
  return Array.from(bodies).flatMap(([, body]) =>
    focusPairs(body.replace(/<[^>]+>/g, ""), [snippet]),
  );
}

test("不同单位不能退成裸数互标", () => {
  assert.deepEqual(focusPairs("浓度为 0.5 ppm。", ["浓度为 0.5 ppb。"]), []);
  assert.deepEqual(focusPairs("压力为 125 psi。", ["压力为 125 bar。"]), []);
});

test("粗体内的句号隔开前句，乙组证据不得指向甲组数字", () => {
  const text = "**甲组 84%。** 乙组 91.5%[E1]";
  assert.deepEqual(e1Focus(text, "乙组 84%。"), []);
  assert.deepEqual(e1Focus(text, "乙组 91.5%。"), [["91.5%", 0]]);
});

test("粗体里的外链保留原目标，不能再套来源跳转", () => {
  const html = renderWithSources("**[84%](https://example.invalid)** [E1]");
  assert.match(html, /<a href="https:\/\/example\.invalid">84%<\/a>/);
  for (const [, body] of html.matchAll(/<span\b[^>]*data-evidence=[^>]*>(.*?)<\/span>/gs)) {
    assert.doesNotMatch(body, /<a\b/);
  }
});

test("普通粗体中的量值和完整短句仍能指向摘录", () => {
  assert.deepEqual(e1Focus("压力为 **125 kPa** [E1]", "压力为 125 kPa。"), [["125 kPa", 0]]);
  const quote = "复测时保持恒温";
  assert.deepEqual(e1Focus("**复测时保持恒温** [E1]", quote), [[quote, 0]]);
});
