import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import {
  example,
  excerpt,
  matchesExample,
  parseTable,
  passageJump,
  passages,
} from "../src/experiments/model.ts";

test("复算公开延迟示例，指标在 0.01 个百分点误差内", () => {
  const text = readFileSync(
    new URL("../../backend/tests/fixtures/attention-recheck.md", import.meta.url),
    "utf8",
  );
  assert.ok(matchesExample(text));
  assert.ok(!matchesExample("这里仅有 0.261365"));
  const input = JSON.parse(example.input_json);
  const measured =
    (input.heads_8_ms / input.heads_1_ms - 1) * JSON.parse(example.params_json).scale;
  assert.ok(Math.abs(measured - example.expected) <= example.tolerance);
  assert.ok(!example.code.includes(String(example.expected)));
});

test("连续原文保留检索点，未在 UTF-16 代理对中截断", () => {
  const source = "x".repeat(3999) + "🌐" + "z".repeat(5000) + "needle";
  assert.equal(excerpt(source), "x".repeat(3999));
  const selected = excerpt(source, "needle");
  assert.ok(source.includes(selected) && selected.includes("needle") && selected.length <= 4000);
});

test("原文回跳区分 Markdown 段落、PDF 页和表格文字", () => {
  const block = {
    id: "b1",
    text: "",
    markup: "",
    lines: [{ text: "a" }, { text: "b" }],
    reading_order: 6,
    page: 3,
    bbox: [0, 90, 130, 155],
  };
  const [pdf] = passages({ engine: "pymupdf", blocks: [block] });
  assert.equal(pdf.location, "第 3 页");
  assert.equal(pdf.text, "a\nb");
  assert.equal(passageJump(pdf).topPt, 90);
  const [markdown] = passages({
    engine: "markdown",
    blocks: [{ ...block, content_source: "markdown", page: 1 }],
  });
  assert.equal(markdown.location, "第 7 段");
  assert.equal(passageJump(markdown).paragraph, 7);
});

test("表格转换保留列名、字符串编码、空值与数值", () => {
  for (const text of [
    "name,value\n001,23.29",
    "name\tvalue\r\n001\t23.29\r\n",
    "| name | value |\n| --- | --: |\n| 001 | 23.29 |",
  ]) {
    assert.deepEqual(JSON.parse(parseTable(text)), [{ name: "001", value: 23.29 }]);
  }
  assert.deepEqual(JSON.parse(parseTable("name\tvalue\nid\t")), [{ name: "id", value: "" }]);
  assert.deepEqual(JSON.parse(parseTable("id,ms\n9007199254740993,2.1e-4")), [
    { id: "9007199254740993", ms: 0.00021 },
  ]);
});

test("列名重复、缺行、列数不齐、复杂 CSV 停止转换", () => {
  for (const bad of ["x,x\n1,2", "x,y", "a,b\n1", 'x,y\n"h,i",1'])
    assert.throws(() => parseTable(bad));
});
