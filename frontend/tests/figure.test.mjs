import assert from "node:assert/strict";
import test from "node:test";
import { figureData, figureSource } from "../src/studio/figure.ts";

test("历史图解只保留三种已声明的图和字符串", () => {
  for (const kind of ["flow", "bars", "compare"]) {
    const data = {
      kind,
      title: 'A "B" 中文',
      rows: [
        ["起点", "0%"],
        ["终点", "96.2%"],
      ],
    };
    assert.deepEqual(figureData(figureSource(data)), data);
  }
});
test("多语句、动作、非字符串、超长和不等单位不送解释器", () => {
  const valid = 'root = Figure("bars","变化",[["甲","12%"],["乙","25%"]])';
  for (const input of [
    valid + "\nvalue=Run()",
    valid.replace('"12%"', "SomeTool()"),
    valid.replace('"12%"', "12"),
    valid.replace("25%", "25"),
    valid.replace("25%", "101%"),
    valid.replace("bars", "plot"),
    valid.repeat(99),
    valid.slice(0, -1),
    valid.replace("变化", "a".repeat(41)),
  ]) {
    assert.equal(figureData(input), null);
  }
});
